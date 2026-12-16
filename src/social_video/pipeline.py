"""Stage orchestration.

Each stage reads and writes artifacts on disk, so a run is resumable: if
transcription succeeds and rendering fails, re-running does not re-transcribe.
Stages are individually callable from the CLI, which is how an agent drives
them one at a time while thinking in between.
"""

from __future__ import annotations

import json
import logging
import time
from fractions import Fraction
from pathlib import Path

from social_video.analysis.scenes import detect_scenes, scene_cut_times
from social_video.captions.ass import write_ass
from social_video.captions.chunk import build_caption_track
from social_video.captions.features import (
    CAPTION_LAYOUT_ESTIMATED,
    CAPTION_LAYOUT_MEASURED,
    caption_features,
    highlight_possible,
)
from social_video.captions.srt import write_srt, write_vtt
from social_video.editorial.acoustic import AcousticEdges, file_loader
from social_video.editorial.compile import compile_plan, fit_to_picture
from social_video.editorial.draft import draft_edit_plan
from social_video.edl.levels import MAX_LEVEL_GAIN_DB
from social_video.edl.render import QUALITIES, Quality, render_edl
from social_video.edl.timeline import Timeline
from social_video.errors import ValidationError
from social_video.ffmpeg.fonts import default_caption_font
from social_video.ffmpeg.probe import probe
from social_video.fsutil import atomic_write_text, sha256_file, utc_timestamp
from social_video.profiles import load_brand, load_profile
from social_video.qa.checks import check_render
from social_video.qa.contact_sheet import boundary_sheets, contact_sheet
from social_video.reframe.plan import plan_reframe
from social_video.render_log import record_render
from social_video.schemas.base import load_artifact, save_artifact
from social_video.schemas.brand import (
    BrandProfile,
    CaptionBackgroundStyle,
    CaptionStyle,
    OutputProfile,
)
from social_video.schemas.captions import CaptionTrack
from social_video.schemas.config import BrandContract
from social_video.schemas.edl import EDL, ReframeMode
from social_video.schemas.motion import MotionElementType, MotionPlan
from social_video.schemas.plan import EditPlan
from social_video.schemas.qa import QACheck, QAReport, QASeverity, RenderManifest
from social_video.schemas.source import SourceManifest
from social_video.schemas.transcript import Transcript
from social_video.schemas.workflow import RemotionLicenseAttestation, Renderer
from social_video.sources import build_manifest, merge_manifest
from social_video.transcribe.base import TranscriptionOptions
from social_video.transcribe.quality import assess_transcript
from social_video.transcribe.service import transcribe_source
from social_video.transcript.pack import pack_transcripts
from social_video.workspace.layout import Workspace

log = logging.getLogger(__name__)


def record_stage(workspace: Workspace, stage: str, detail: dict | None = None) -> None:
    """Persist stage completion so a later run can tell what is already done."""
    state: dict = {}
    if workspace.state.is_file():
        try:
            state = json.loads(workspace.state.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            log.warning(
                "%s could not be read (%s); the record of finished stages starts again",
                workspace.state,
                exc,
            )
            state = {}
    state[stage] = {
        "at": utc_timestamp(),
        **(detail or {}),
    }
    atomic_write_text(workspace.state, json.dumps(state, indent=2, ensure_ascii=False))


def stage_ingest(
    source: Path, workspace: Workspace, *, source_id: str | None = None
) -> SourceManifest:
    """Probe the sources and write the manifest, keeping sources added before.

    ``source_id`` names a single source file the way the plan will.
    """
    workspace.ensure()
    if source_id is not None:
        from social_video.sources import add_source

        manifest, _entry, _status = add_source(SourceManifest(), source, source_id=source_id)
    else:
        manifest = build_manifest([source])
    if workspace.source_manifest.is_file():
        existing = load_artifact(SourceManifest, workspace.source_manifest)
        manifest = merge_manifest(existing, manifest)
    save_artifact(manifest, workspace.source_manifest)
    record_stage(workspace, "ingest", {"sources": manifest.ids})
    return manifest


def stage_transcribe(
    source: Path,
    workspace: Workspace,
    *,
    options: TranscriptionOptions,
    backend: str | None = None,
    force: bool = False,
) -> Transcript:
    """The source's transcript for a stage that needs one.

    A stage reading words -- plan, cuts, motion, b-roll -- uses the workspace
    transcript whatever model made it, so its default model never replaces a
    medium or corrected transcript; `transcribe` and --force choose again.
    """
    current = None if force else _existing_transcript(source, workspace, options.audio_track)
    transcript = current or transcribe_source(
        source, workspace, options=options, backend_name=backend, force=force
    )
    # Pack every transcript in the workspace, not just this one: a project with
    # several sources would otherwise lose the others from the agent's view
    # each time a new source was transcribed.
    _repack(workspace)
    from social_video.analysis.speech import recording_quiet_spans

    quiet = recording_quiet_spans(source, track=options.audio_track)
    quality = assess_transcript(transcript, requested_language=options.language, quiet=quiet)
    atomic_write_text(
        workspace.analysis / f"{transcript.source_id}.transcript-quality.json",
        json.dumps(quality.to_dict(), indent=2, ensure_ascii=False),
    )
    record_stage(
        workspace,
        "transcribe",
        {
            "provider": transcript.provider,
            "words": len(transcript.words),
            "quality_ok": quality.ok,
            "suggested_model": quality.suggested_model,
        },
    )
    return transcript


def _existing_transcript(source: Path, workspace: Workspace, track: int) -> Transcript | None:
    from social_video.transcribe.service import workspace_transcript

    try:
        return workspace_transcript(source, workspace, audio_track=track)
    except FileNotFoundError:
        return None


def repack_workspace(workspace: Workspace) -> None:
    """Rebuild the packed transcript after a transcript changed in place."""
    _repack(workspace)


def _repack(workspace: Workspace) -> None:
    """Rebuild the packed transcript from everything in the workspace."""
    transcripts = []
    for path in sorted(workspace.transcripts.glob("*.json")):
        try:
            transcripts.append(load_artifact(Transcript, path))
        except ValidationError as exc:
            log.warning("skipping unreadable transcript %s: %s", path.name, exc)
    if transcripts:
        pack_transcripts(transcripts, output=workspace.packed_transcript)


def stage_analyze(source: Path, workspace: Workspace) -> list[float]:
    """Scene detection. Informs framing and cut placement; decides nothing."""
    scenes = detect_scenes(source)
    cuts = scene_cut_times(scenes)
    atomic_write_text(
        workspace.analysis / f"{source.stem}.scenes.json",
        json.dumps(
            {"scenes": [{"start": s, "end": e} for s, e in scenes], "cuts": cuts},
            indent=2,
        ),
    )
    record_stage(workspace, "analyze", {"scenes": len(scenes)})
    return cuts


def stage_plan(
    transcript: Transcript,
    workspace: Workspace,
    profile: OutputProfile,
    *,
    goal: str = "",
) -> EditPlan:
    plan = draft_edit_plan(transcript, profile, goal=goal)
    if workspace.project_context.is_file():
        from social_video.schemas.project_context import ProjectContext

        context = load_artifact(ProjectContext, workspace.project_context)
        plan.style_sources = context.style_sources
    save_artifact(plan, workspace.edit_plan)
    record_stage(workspace, "plan", {"items": len(plan.items)})
    return plan


def stage_compile(
    plan: EditPlan,
    transcript: Transcript,
    workspace: Workspace,
    profile: OutputProfile,
    *,
    reframe: ReframeMode | None = None,
    transcripts: dict[str, Transcript] | None = None,
    edges: AcousticEdges | None = None,
    notes: list[str] | None = None,
) -> EDL:
    """Compile the plan, then pin the motion plan's labels to the scenes it made.

    ``transcripts`` are the other recordings a multi-source plan keeps words
    from; `plan_transcripts` loads them from the workspace. ``edges`` moves
    range edges onto the heard speech; `speech_edges` builds one. ``notes``
    collects what was changed to keep each range inside its picture.
    """
    edl = compile_plan(
        plan, transcript, profile, reframe_mode=reframe, transcripts=transcripts, edges=edges
    )
    edl, fitted = fit_to_picture(edl, picture_lengths(workspace, edl))
    for note in fitted:
        log.warning("%s", note)
    if notes is not None:
        notes += fitted
    if workspace.brand_contract.is_file():
        from social_video.project_config import apply_contract_to_edl

        contract = load_artifact(BrandContract, workspace.brand_contract)
        edl = apply_contract_to_edl(edl, contract)
    # Labels first: a plan they do not fit must not leave a new EDL behind.
    pin_workspace_labels(workspace, edl)
    save_artifact(edl, workspace.edl)
    edl = sync_end_hold(workspace, edl)
    record_stage(workspace, "compile", {"ranges": len(edl.ranges)})
    return edl


def stage_story(
    plan: EditPlan, workspace: Workspace, profile: OutputProfile, *, captions: bool = True
) -> tuple[EDL, CaptionTrack | None]:
    """Compile a text story: muted shots in order, each sentence over its shot.

    Nothing is transcribed. The captions are the brief's sentences, drawn as
    the contract's `story_caption` asks (centred and larger by default).
    """
    from social_video.editorial.story import compile_story, story_style, story_track

    edl = compile_story(plan, width=profile.width, height=profile.height)
    edl, fitted = fit_to_picture(edl, picture_lengths(workspace, edl))
    for note in fitted:
        log.warning("%s", note)
    contract = None
    if workspace.brand_contract.is_file():
        from social_video.project_config import apply_contract_to_edl

        contract = load_artifact(BrandContract, workspace.brand_contract)
        edl = apply_contract_to_edl(edl, contract)
    pin_workspace_labels(workspace, edl)
    save_artifact(edl, workspace.edl)
    edl = sync_end_hold(workspace, edl)
    record_stage(workspace, "compile", {"ranges": len(edl.ranges), "mode": "text_story"})
    if not captions:
        return edl, None
    brand = load_workspace_brand(workspace)
    story = contract.story_caption if contract else None
    style = story_style(
        brand.captions,
        font_size_pct=story.font_size_pct if story else 5.0,
        position=story.position if story else "center",
    )
    track = story_track(edl, style)
    styled = brand.model_copy(update={"captions": style})
    track, _ass = stage_captions([], edl, workspace, styled, prebuilt=track)
    return edl, track


def picture_lengths(workspace: Workspace, edl: EDL) -> dict[str, float]:
    """How long the picture of each recording the edit shows runs, in seconds.

    The video stream, not the file: a phone recording's sound can outlast it.
    A recording missing from the manifest, or without a stated stream length,
    is left out.
    """
    if not workspace.source_manifest.is_file():
        return {}
    manifest = load_artifact(SourceManifest, workspace.source_manifest)
    lengths: dict[str, float] = {}
    for source_id in {r.effective_video_source for r in edl.ranges}:
        try:
            path = manifest.by_id(source_id).resolved_path()
        except KeyError:
            continue
        video = probe(path).video if path.is_file() else None
        if video is not None and video.duration:
            lengths[source_id] = video.duration
    return lengths


def speech_edges(workspace: Workspace, transcripts: list[Transcript]) -> AcousticEdges | None:
    """Edge refinement over the recordings these transcripts came from.

    ``None`` when a recording is missing from the source manifest: its sound
    cannot be measured, so its words are trusted as they are.
    """
    if not workspace.source_manifest.is_file():
        return None
    manifest = load_artifact(SourceManifest, workspace.source_manifest)
    paths: dict[str, tuple[Path, int]] = {}
    for transcript in transcripts:
        try:
            entry = manifest.by_id(transcript.source_id)
        except KeyError:
            return None
        paths[transcript.source_id] = (entry.resolved_path(), transcript.audio_track)
    return AcousticEdges(file_loader(paths))


def compile_transcripts(
    plan: EditPlan,
    workspace: Workspace,
    source: Path | None,
    *,
    options: TranscriptionOptions,
    backend: str | None = None,
) -> tuple[Transcript, dict[str, Transcript]]:
    """The primary transcript and every other one the plan keeps words from.

    The workspace transcript is the source of truth for every recording, the
    primary included, so a correction made there reaches the edit. A primary
    without sound -- a picture whose voice the plan takes from elsewhere -- or
    no primary at all is fine when the plan's sound is transcribed.
    """
    from social_video.paths import normalize_user_path
    from social_video.transcribe.service import workspace_transcript

    primary: Transcript | None = None
    if source is not None:
        path = normalize_user_path(source)
        silent = path.is_file() and not probe(path).has_audio
        if not silent:
            if path.is_file():
                primary = workspace_transcript(path, workspace, audio_track=options.audio_track)
            if primary is None:
                primary = stage_transcribe(path, workspace, options=options, backend=backend)
    others = plan_transcripts(plan, workspace, primary=primary.source_id if primary else None)
    if primary is not None:
        return primary, others
    for item in sorted(plan.kept, key=lambda i: i.order if i.order is not None else 0):
        if item.sound_source in others:
            return others.pop(item.sound_source), others
    raise ValidationError(
        "the plan keeps no words from a transcribed recording; transcribe the sound it uses "
        "into this workspace, or pass a source video with sound"
    )


def plan_transcripts(
    plan: EditPlan, workspace: Workspace, *, primary: str | None
) -> dict[str, Transcript]:
    """The transcripts of every recording a plan keeps words from, but the primary."""
    wanted = {item.sound_source for item in plan.kept} - {primary}
    found: dict[str, Transcript] = {}
    for source_id in sorted(wanted):
        tracks = sorted(workspace.transcripts.glob(f"{source_id}.track*.json"))
        candidates = [workspace.transcript_for(source_id), *tracks]
        path = next((c for c in candidates if c.is_file()), None)
        if path is None:
            raise ValidationError(
                f"the plan keeps words from {source_id!r}, which has no transcript in "
                f"{workspace.transcripts}; run `transcribe` on that recording with this workspace"
            )
        loaded = load_artifact(Transcript, path)
        if loaded.source_id != source_id:
            # Its words would be looked up under the other id, find no range
            # and leave this recording's part of the edit without captions.
            raise ValidationError(
                f"{path} holds a transcript of {loaded.source_id!r}, but the plan keeps words "
                f"from {source_id!r} and the workspace knows the recording by that name. "
                f"Transcribe it again into this workspace, or set its source_id to "
                f"{source_id!r} if it is the same recording"
            )
        found[source_id] = loaded
    return found


def uncaptioned_sources(edl: EDL, transcripts: list[Transcript]) -> list[str]:
    """Recordings the edit hears that no transcript covers, so their words get no captions."""
    heard = {r.effective_audio_source for r in edl.ranges if not r.muted}
    covered = {t.source_id for t in transcripts}
    return sorted(heard - covered)


def uncaptioned_warning(edl: EDL, transcripts: list[Transcript]) -> str | None:
    missing = uncaptioned_sources(edl, transcripts)
    if not missing:
        return None
    seconds = sum(r.output_duration for r in edl.ranges if r.effective_audio_source in missing)
    have = ", ".join(sorted({t.source_id for t in transcripts})) or "none"
    return (
        f"no transcript of {', '.join(repr(m) for m in missing)}, which the edit hears for "
        f"{seconds:.1f}s: those words get no captions. Transcripts here are of: {have}. "
        "Transcribe that recording into this workspace, or check the source_id in its "
        "transcript"
    )


def sync_end_hold(workspace: Workspace, edl: EDL) -> EDL:
    """Hold the edit for a held end card, and place the card after the last word."""
    from social_video.motion.layout import held_end_card

    if not workspace.motion_plan.is_file():
        return edl
    plan = load_artifact(MotionPlan, workspace.motion_plan)
    updated, placed, note = held_end_card(plan, edl)
    if note is None:
        return edl
    from social_video.schemas.base import save_artifacts_atomically

    save_artifacts_atomically({workspace.edl: updated, workspace.motion_plan: placed})
    log.info("%s", note)
    return updated


def pin_workspace_labels(workspace: Workspace, edl: EDL) -> list[str]:
    """Pin the motion plan's labels to the compiled scenes; say what moved."""
    from social_video.motion.layout import labels, pin_labels

    if not workspace.motion_plan.is_file():
        return []
    plan = load_artifact(MotionPlan, workspace.motion_plan)
    if not labels(plan.elements):
        return []
    elements, notes = pin_labels(plan.elements, edl)
    if notes:
        updated = plan.model_copy(update={"elements": sorted(elements, key=lambda e: e.start)})
        save_artifact(MotionPlan.model_validate(updated.model_dump()), workspace.motion_plan)
        for note in notes:
            log.info("pinned %s", note)
    return notes


def stage_reframe(
    edl: EDL,
    manifest: SourceManifest,
    workspace: Workspace,
    *,
    scene_cuts: list[float] | None = None,
) -> EDL:
    """Attach a reframe plan to each range that needs one."""
    if edl.default_reframe is ReframeMode.FIT:
        return edl
    for rng in edl.ranges:
        if rng.reframe is not None:
            continue
        source = manifest.by_id(rng.effective_video_source).resolved_path()
        rng.reframe = plan_reframe(
            source,
            start=rng.effective_video_start,
            end=rng.visual_content_end,
            out_width=edl.output_width,
            out_height=edl.output_height,
            mode=edl.default_reframe,
            scene_cuts=scene_cuts,
            # Speaker detection correlates mouth movement with the audio that was
            # transcribed, which is not always the video file's own first track.
            audio_source=manifest.by_id(rng.effective_audio_source).resolved_path(),
            turns=_speaker_turns(workspace, rng),
        )
    save_artifact(edl, workspace.edl)
    record_stage(workspace, "reframe", {"mode": edl.default_reframe.value})
    return edl


def _speaker_turns(workspace: Workspace, rng) -> list[tuple[float, float, str]] | None:
    """Diarized turns for a range, when its picture and sound share a clock.

    Turns are in the audio source's time. They only describe the picture when
    the video comes from the same file at the same offset.
    """
    from social_video.transcribe.diarize import turns_from_transcript

    same_clock = (
        rng.effective_audio_source == rng.effective_video_source
        and abs(rng.effective_audio_start - rng.effective_video_start) < 1e-3
    )
    path = workspace.transcript_for(rng.effective_audio_source, rng.audio_track)
    if not same_clock or not path.is_file():
        return None
    turns = turns_from_transcript(load_artifact(Transcript, path))
    return [(turn.start, turn.end, turn.speaker) for turn in turns] or None


def stage_captions(
    transcript: Transcript | list[Transcript],
    edl: EDL,
    workspace: Workspace,
    brand: BrandProfile,
    *,
    persist_edl: bool = True,
    prebuilt: CaptionTrack | None = None,
    notes: list[str] | None = None,
) -> tuple[CaptionTrack, Path]:
    """Build caption data and render it to ASS, ready for the final burn-in.

    Pass every transcript an edit cuts between; their cues become one track.
    ``persist_edl=False`` sets ``edl.captions`` without writing the workspace
    EDL, for an EDL that is not the edit (an opening variant). A recording
    the edit hears with no transcript is reported in ``notes``, else logged.
    """
    timeline = Timeline(edl)
    from social_video.editorial.brief import opening_line

    previous = workspace.captions / f"{edl.name}.json"
    fixes = []
    if previous.is_file():
        try:
            fixes = load_artifact(CaptionTrack, previous).fixes
        except Exception:  # an unreadable track is being replaced anyway
            fixes = []
    if prebuilt is None and (
        warning := uncaptioned_warning(
            edl, transcript if isinstance(transcript, list) else [transcript]
        )
    ):
        if notes is None:
            log.warning("%s", warning)
        else:
            notes.append(warning)
    track = prebuilt or build_caption_track(
        transcript, timeline, style=brand.captions, opening_text=opening_line(workspace, transcript)
    )
    if fixes:
        from social_video.captions.fix import carry_fixes

        track, lost = carry_fixes(track, fixes, case=brand.captions.case)
        for record in lost:
            log.warning(
                "captions fix %r -> %r (at %.2fs) no longer fits the rebuilt captions; "
                "run it again with `captions fix`",
                record.old, record.new, record.at,
            )  # fmt: skip
    save_artifact(track, workspace.captions / f"{edl.name}.json")
    write_srt(track, workspace.captions / f"{edl.name}.srt")
    write_vtt(track, workspace.captions / f"{edl.name}.vtt")

    font = default_caption_font()
    if font is None:
        log.warning("no usable caption font found; captions may render incorrectly")
    ass_path = write_ass(
        track,
        brand.captions,
        workspace.captions / f"{edl.name}.ass",
        width=edl.output_width,
        height=edl.output_height,
        font_name=brand.captions.font_family or (font.family if font else None),
    )
    edl.captions = str(ass_path)
    if persist_edl:
        save_artifact(edl, workspace.edl)
        record_stage(workspace, "captions", {"cues": len(track.cues)})
    return track, ass_path


def load_workspace_brand(workspace: Workspace, fallback: str = "default") -> BrandProfile:
    if workspace.brand_contract.is_file():
        contract = load_artifact(BrandContract, workspace.brand_contract)
        contract.validate_assets()
        return contract.brand
    return load_brand(fallback)


def no_music_path(output: Path) -> Path:
    """Where a render's copy without its music bed goes: ``NAME-no-music.mp4``."""
    return output.with_name(f"{output.stem}-no-music{output.suffix}")


def stage_render(
    edl: EDL,
    manifest: SourceManifest,
    workspace: Workspace,
    *,
    quality: str = "final",
    captions: Path | None = None,
    output: Path | None = None,
    renderer: Renderer = Renderer.FFMPEG,
    motion_plan: MotionPlan | None = None,
    remotion_license_attestation: RemotionLicenseAttestation | None = None,
    audio_cleanup: bool = True,
    picture_correction: bool = True,
    persist_artifacts: bool = True,
    base_name: str | None = None,
    voice_reference: EDL | None = None,
    music_variant: bool = False,
) -> Path:
    """Render ``edl``; returns the output path.

    ``music_variant``: an edit with a music bed also gets ``NAME-no-music.mp4``
    beside the output, the same picture with the bed left out of the sound.

    ``voice_reference``: the whole edit when ``edl`` is an excerpt of it, so
    the voice repair is decided on the whole (see `render_edl`).

    ``persist_artifacts=False`` keeps adjustments made for this render (a held
    end card, stickers anchored to words) out of the workspace EDL and motion
    plan: a variant must never overwrite the edit it varies. ``base_name``
    gives the Remotion base its own file under ``cache/remotion`` so it does
    not replace the main edit's base.
    """
    started = time.monotonic()
    if motion_plan is not None and workspace.edl.is_file():
        # A held end card lengthens the edit; keep both artifacts agreeing.
        from social_video.motion.layout import held_end_card

        held_edl, held_plan, note = held_end_card(motion_plan, edl)
        if note is not None:
            edl, motion_plan = held_edl, held_plan
            if persist_artifacts:
                from social_video.schemas.base import save_artifacts_atomically

                save_artifacts_atomically({workspace.edl: edl, workspace.motion_plan: motion_plan})
            log.info("%s", note)
    reactive = motion_plan
    if reactive is None and renderer is Renderer.FFMPEG and workspace.motion_plan.is_file():
        # The FFmpeg route draws no graphics, but it does shake the picture.
        reactive = load_artifact(MotionPlan, workspace.motion_plan)
    ffmpeg_shakes = None
    if reactive is not None:
        from social_video.motion.anchors import CHECK, anchor_to_words

        anchored, notes = anchor_to_words(
            reactive, _caption_json(captions, edl), duration=edl.total_duration, edl=edl
        )
        if notes:
            if persist_artifacts:
                save_artifact(anchored, workspace.motion_plan)
            for note in notes:
                (log.warning if note.startswith(CHECK) else log.info)("%s", note)
        if renderer is Renderer.REMOTION:
            motion_plan = anchored
        else:
            from social_video.edl.render import ShakeWindow

            ffmpeg_shakes = [
                ShakeWindow(s.start, s.end, s.amplitude_pct, s.frequency_hz)
                for s in anchored.shakes
            ]
    contract: BrandContract | None = None
    if workspace.brand_contract.is_file():
        contract = load_artifact(BrandContract, workspace.brand_contract)
        contract.validate_assets()
        if edl.brand_profile != contract.project_config_sha256:
            raise ValidationError(
                "EDL brand_profile does not match the compiled project brand contract; "
                "recompile Stage 2 before rendering"
            )
    elif edl.brand_profile:
        # Backward-compatible named profiles remain supported; arbitrary names do not.
        load_brand(edl.brand_profile)
    if motion_plan is not None:
        from social_video.motion.stickers import sticker_problems

        problems = sticker_problems(
            motion_plan,
            energy=contract.brand.motion_energy if contract else "lively",
            allowlist=contract.brand.sticker_allowlist if contract else [],
        )
        from social_video.motion.energy import word_graphic_problems

        problems += word_graphic_problems(
            motion_plan, energy=contract.brand.motion_energy if contract else "lively"
        )
        from social_video.motion.energy import effect_problems

        problems += effect_problems(
            motion_plan,
            energy=contract.brand.motion_energy if contract else "lively",
            duration=edl.total_duration,
            policy=contract.motion_effects if contract else "manual",
        )
        if problems:
            raise ValidationError(
                "the motion plan's word graphics break the brand: " + "; ".join(problems)
            )
    if contract is not None:
        _check_remotion_only(contract, renderer, captions=captions is not None)
        _check_movement(edl, motion_plan if renderer is Renderer.REMOTION else None, contract)
        from social_video.motion.film import load_registry
        from social_video.qa.opening import refuse_card_openings

        refuse_card_openings(
            edl,
            motion_plan if renderer is Renderer.REMOTION else None,
            contract.opening,
            sources=manifest,
            film_segments=load_registry(workspace).segments,
        )
    # A rounded caption box on the FFmpeg route is drawn by libass from the
    # same measured layout the Remotion compositor uses.
    rounded_on_ffmpeg = (
        renderer is Renderer.FFMPEG
        and contract is not None
        and captions is not None
        and contract.brand.captions.background_style.value == "rounded_box"
    )
    if (
        renderer is Renderer.FFMPEG
        and not rounded_on_ffmpeg
        and contract is not None
        and contract.brand.label_style == "scene_frame"
        and workspace.motion_plan.is_file()
    ):
        log.warning(
            "label_style: scene_frame is drawn on the FFmpeg route only around rounded-box "
            "captions; this render draws no labels. Use background_style: rounded_box or "
            "render with Remotion."
        )
    if renderer is Renderer.FFMPEG and edl.end_hold > 0:
        log.warning(
            "the edit holds its last frame %.2fs for an end card, which only the Remotion "
            "route draws; this render shows the held frame in silence",
            edl.end_hold,
        )
    q: Quality = QUALITIES[quality]
    out_dir = workspace.previews if quality != "final" else workspace.final
    output = output or out_dir / ("final.mp4" if quality == "final" else "preview.mp4")
    render_target = output
    if renderer is Renderer.REMOTION:
        if remotion_license_attestation is None:
            raise ValidationError("Remotion rendering requires a saved license attestation")
        if motion_plan is None:
            raise ValidationError(
                f"Remotion is enabled but MotionPlan was not provided ({workspace.motion_plan})"
            )
        render_target = workspace.cache / "remotion" / f"{base_name or f'base-{quality}'}.mp4"
        render_target.parent.mkdir(parents=True, exist_ok=True)
    caption_track: CaptionTrack | None = None
    remotion_caption_style = None
    base_captions = captions
    if captions is not None and contract is not None:
        json_path = captions.with_suffix(".json")
        if renderer is Renderer.REMOTION and not json_path.is_file():
            raise ValidationError(
                f"caption data required for branded Remotion captions is missing: {json_path}"
            )
        if json_path.is_file():
            caption_track = load_artifact(CaptionTrack, json_path)
        if renderer is Renderer.REMOTION:
            remotion_caption_style = _drawn_caption_style(contract, caption_track)
            base_captions = None
    caption_fonts_dir: Path | None = None
    boxed_layout = None
    scene_framed = False
    if rounded_on_ffmpeg:
        assert contract is not None and captions is not None
        base_captions, boxed_layout, caption_fonts_dir, scene_framed = _rounded_box_captions(
            captions, contract, edl, workspace
        )
        caption_track = load_artifact(CaptionTrack, captions.with_suffix(".json"))
    # The project decides whether the voice is repaired; `audio_cleanup=False`
    # is the per-render escape hatch, so one render can be compared with the
    # untouched audio without editing the contract.
    cleanup_policy = (
        contract.audio_cleanup_policy if contract is not None and audio_cleanup else "none"
    )
    # The same for the picture: the contract decides, one render can opt out.
    picture_policy = (
        contract.picture_policy if contract is not None and picture_correction else "none"
    )
    # A Motion segment cannot be re-exported from the workspace, so a missing
    # or altered one stops the render rather than being dropped or trusted.
    from social_video.motion.film import segment_evidence

    film_segments = segment_evidence(workspace, edl)
    quiet_audio = (
        workspace.cache / f"{output.stem}-no-music.m4a"
        if music_variant and edl.audio_bed is not None
        else None
    )
    manifest_obj = render_edl(
        edl,
        manifest,
        render_target,
        quality=q,
        caption_file=base_captions,
        audio_cleanup_policy=cleanup_policy,
        level_max_gain_db=(
            contract.speech_level_max_gain_db if contract is not None else MAX_LEVEL_GAIN_DB
        ),
        caption_fonts_dir=caption_fonts_dir,
        shakes=ffmpeg_shakes,
        voice_reference=voice_reference,
        picture_policy=picture_policy,
        quiet_audio=quiet_audio,
    )
    if renderer is Renderer.REMOTION:
        from social_video.remotion import render_motion_design

        assert motion_plan is not None  # checked before the technical base render
        base_info = probe(render_target)
        if base_info.video is None:
            raise ValidationError("technical base render has no video stream")
        rate = float(Fraction(manifest_obj.frame_rate))
        duration_in_frames = (
            base_info.video.nb_frames
            if base_info.video.nb_frames is not None
            else round(manifest_obj.duration * rate)
        )
        render_plan = motion_plan.model_copy(deep=True)
        if contract is not None:
            for line in brand_overrides(motion_plan, contract):
                log.info(line)
            render_plan.font_family = contract.brand.captions.font_family
            render_plan.font_path = contract.resolved_font_file
            render_plan.accent_color = contract.brand.accent_colour
            render_plan.text_color = contract.brand.captions.primary_colour
            render_plan.background_color = contract.brand.background_colour
            render_plan.style = contract.brand.style_pack
        custom_files: dict[str, Path] = {}
        if any(e.type is MotionElementType.CUSTOM for e in render_plan.elements):
            from social_video.motion.custom import check_components, without_rejected

            checked = check_components(render_plan, workspace.root)
            custom_files = checked.accepted()
            manifest_obj.custom_applied, manifest_obj.custom_rejected = checked.evidence()
            for rejected in manifest_obj.custom_rejected:
                log.warning(
                    "custom element %r left out: %s",
                    rejected["component"],
                    "; ".join(rejected["problems"]),
                )
            render_plan = without_rejected(render_plan, checked)
        props_library: dict[str, Path] = {}
        if any(e.type is MotionElementType.PROP for e in render_plan.elements):
            from social_video.motion.props import plan_props

            if contract is None or not contract.prop_library:
                raise ValidationError(
                    "a prop comes from the project's prop library; compile the project "
                    "config (brand contract) for this edit first"
                )
            props_library, manifest_obj.props_applied = plan_props(
                render_plan, Path(contract.prop_library)
            )
        _rendered, applied_caption_features, caption_layout = render_motion_design(
            render_target,
            output,
            render_plan,
            duration_in_frames=duration_in_frames,
            fps=rate,
            width=base_info.video.width,
            height=base_info.video.height,
            staging_root=workspace.cache / "remotion",
            captions=caption_track,
            caption_style=remotion_caption_style,
            logo_path=(
                Path(contract.resolved_logo_file)
                if contract and contract.resolved_logo_file
                else None
            ),
            logo_usage=contract.brand.logo_usage if contract else "none",
            safe_margins=contract.safe_margins if contract else None,
            label_style=contract.brand.label_style if contract else "chip",
            secondary_colour=contract.brand.secondary_colour if contract else "#1F2430",
            brand_colours=contract.brand.brand_colours if contract else None,
            custom_components=custom_files,
            edl=edl,
            title_font_path=(
                Path(contract.resolved_title_font_file)
                if contract and contract.resolved_title_font_file
                else None
            ),
            title_font_family=contract.brand.title_font_family if contract else None,
            props_library=props_library,
        )
        final_info = probe(output)
        manifest_obj.output = str(output)
        manifest_obj.duration = final_info.duration
        if final_info.video is None:
            raise ValidationError("Remotion output has no video stream")
        manifest_obj.width = final_info.video.width
        manifest_obj.height = final_info.video.height
        from social_video.remotion_runtime import locate_runtime

        runtime = locate_runtime()
        manifest_obj.tool_versions["remotion"] = runtime.locked_version if runtime else "unknown"
        manifest_obj.base_render = str(render_target)
        manifest_obj.stickers_applied = _sticker_evidence(render_plan)
        manifest_obj.icons_applied = _icon_evidence(render_plan)
        manifest_obj.effects_applied = _effect_evidence(render_plan)
        manifest_obj.ending_applied = _ending_evidence(render_plan, edl.total_duration)
        manifest_obj.hook_title_applied = _hook_title_evidence(render_plan)
    else:
        # libass draws the ASS track; it honours the same contracted features.
        # A plain track wraps inside libass, so there is no measured layout to
        # record; a rounded-box track was laid out here and records its layout.
        caption_layout = boxed_layout
        style = _drawn_caption_style(contract, caption_track) if contract else None
        applied_caption_features = caption_features(
            style,
            caption_track,
            highlight=highlight_possible(style, caption_track),
        )
        if boxed_layout is not None:
            applied_caption_features.append(
                CAPTION_LAYOUT_MEASURED if boxed_layout.measured else CAPTION_LAYOUT_ESTIMATED
            )
        if scene_framed:
            from social_video.captions.features import SCENE_FRAME

            applied_caption_features.append(SCENE_FRAME)
    if contract is not None:
        manifest_obj.brand_contract_sha256 = contract.project_config_sha256
        manifest_obj.caption_style = _drawn_caption_style(contract, caption_track).model_dump(
            mode="json", exclude={"schema_version"}
        )
        manifest_obj.caption_renderer = (
            ("remotion" if renderer is Renderer.REMOTION else "libass")
            if captions is not None
            else ""
        )
        manifest_obj.caption_features = applied_caption_features if captions is not None else []
        if caption_layout is not None and captions is not None:
            manifest_obj.caption_layout = caption_layout.evidence()
    if quiet_audio is not None and quiet_audio.is_file():
        from social_video.edl.render import mux_audio

        quiet_video = mux_audio(output, quiet_audio, no_music_path(output))
        quiet_audio.unlink(missing_ok=True)
        manifest_obj.no_music_output = str(quiet_video)
        manifest_obj.no_music_sha256 = sha256_file(quiet_video)
        log.info("without the music bed: %s", quiet_video)
    elif music_variant and workspace.root.resolve() in no_music_path(output).resolve().parents:
        # A copy left from an earlier render with a bed is not this render.
        no_music_path(output).unlink(missing_ok=True)
    manifest_obj.captions_burned = captions is not None
    manifest_obj.logo_applied = bool(
        contract
        and contract.resolved_logo_file
        and contract.brand.logo_usage != "none"
        and renderer is Renderer.REMOTION
    )
    manifest_obj.brand_safe_margins = contract.safe_margins if contract else {}
    elapsed = time.monotonic() - started
    manifest_obj.render_seconds = round(elapsed, 2)
    manifest_obj.motion_film_segments = film_segments
    save_artifact(manifest_obj, workspace.renders / f"{output.stem}.manifest.json")
    record_render(
        renderer=renderer.value,
        quality=quality,
        width=manifest_obj.width,
        height=manifest_obj.height,
        output_seconds=manifest_obj.duration,
        elapsed_seconds=elapsed,
        motion_elements=len(motion_plan.elements) if motion_plan else 0,
        captions=captions is not None,
    )
    record_stage(
        workspace,
        f"render:{quality}",
        {"output": str(output), "renderer": renderer.value, "seconds": round(elapsed, 1)},
    )
    return output


def brand_overrides(plan: MotionPlan, contract: BrandContract) -> list[str]:
    """What the brand contract replaces in a motion plan, one line per value.

    The contract owns the motion layer's colours, font and style pack, so a
    render never draws a plan's own values for them; brand QA could not
    otherwise vouch for what was drawn. Saying so beats changing it silently.
    """
    brand = contract.brand
    pairs = (
        ("accent_color", plan.accent_color, brand.accent_colour),
        ("text_color", plan.text_color, brand.captions.primary_colour),
        ("background_color", plan.background_color, brand.background_colour),
        ("font_family", plan.font_family, brand.captions.font_family),
        ("style", plan.style, brand.style_pack),
    )
    return [
        f"motion-plan {name} {mine!r} is replaced by the brand contract's {theirs!r}"
        for name, mine, theirs in pairs
        if str(mine).casefold() != str(theirs).casefold()
    ]


def _rounded_box_captions(captions: Path, contract: BrandContract, edl: EDL, workspace: Workspace):
    """Lay out the caption track and write it as a rounded-box ASS document."""
    from social_video.captions.ass import render_boxed_ass
    from social_video.captions.fit import layout_captions
    from social_video.ffmpeg.fonts import font_family_name
    from social_video.fsutil import atomic_write_bytes

    json_path = captions.with_suffix(".json")
    if not json_path.is_file():
        raise ValidationError(
            f"caption data required to draw rounded caption boxes is missing: {json_path}"
        )
    track = load_artifact(CaptionTrack, json_path)
    style = contract.brand.captions
    font_file = Path(contract.resolved_font_file) if contract.resolved_font_file else None
    layout = layout_captions(
        list(track.cues),
        style,
        width=edl.output_width,
        height=edl.output_height,
        safe_margins=contract.safe_margins,
        font_file=font_file,
    )
    scene = _scene_frame_drawing(contract, edl, workspace, font_file)
    document = render_boxed_ass(
        track,
        style,
        layout,
        width=edl.output_width,
        height=edl.output_height,
        safe_margins=contract.safe_margins,
        font_name=(font_family_name(font_file) if font_file else None) or style.font_family,
        scene=scene,
    )
    target = workspace.cache / "captions" / f"{captions.stem}.rounded.ass"
    atomic_write_bytes(target, document.encode("utf-8"))
    return target, layout, (font_file.parent if font_file else None), scene is not None


def _scene_frame_drawing(
    contract: BrandContract, edl: EDL, workspace: Workspace, font_file: Path | None
):
    """The labels of the workspace's motion plan as scene frames, when the
    contract asks for them; the FFmpeg route draws no other motion graphic."""
    from social_video.captions.ass import SceneFrameDrawing
    from social_video.motion.layout import labels, scene_frame_geometry

    if contract.brand.label_style != "scene_frame" or not workspace.motion_plan.is_file():
        return None
    found = labels(load_artifact(MotionPlan, workspace.motion_plan).elements)
    if not found:
        return None
    return SceneFrameDrawing(
        geometry=scene_frame_geometry(
            contract.brand.captions,
            width=edl.output_width,
            height=edl.output_height,
            safe_margins=contract.safe_margins,
        ),
        labels=found,
        accent=contract.brand.accent_colour,
        secondary=contract.brand.secondary_colour,
        font_file=font_file,
    )


def _check_movement(edl: EDL, plan: MotionPlan | None, contract: BrandContract) -> None:
    """Hold every zoom -- a range's static one and a timed punch-in -- to the brand."""
    limit = contract.brand.punch_in_max
    problems = [
        f"range {index} zooms to {rng.zoom:g}, above the brand limit {limit:g}"
        for index, rng in enumerate(edl.ranges)
        if rng.zoom > limit + 1e-9
    ]
    if plan is not None:
        from social_video.motion.energy import energy_preset

        problems += plan.punch_in_problems(limit=limit, intensity=contract.brand.motion_intensity)
        problems += plan.transition_problems(
            per_minute=energy_preset(contract.brand.motion_energy).transitions_per_minute,
            duration=edl.total_duration,
        )
    if problems:
        raise ValidationError(
            "movement exceeds the project's brand contract:\n"
            + "\n".join(f"  - {p}" for p in problems)
        )


def _check_remotion_only(contract: BrandContract, renderer: Renderer, *, captions: bool) -> None:
    """Refuse a contract the FFmpeg route cannot draw rather than approximate it."""
    if renderer is not Renderer.FFMPEG:
        return
    problems = []
    style = contract.brand.captions
    if captions and style.background_style is CaptionBackgroundStyle.ROUNDED_LINES:
        problems.append("caption background_style: rounded_lines")
    if captions and style.emphasis_words and style.emphasis_mark != "none":
        problems.append(f"caption emphasis_mark: {style.emphasis_mark}")
    if captions and style.upcoming_word_opacity < 1.0:
        problems.append(f"caption upcoming_word_opacity: {style.upcoming_word_opacity:g}")
    if problems:
        raise ValidationError(
            "the brand contract asks for what only the Remotion route draws: "
            + ", ".join(problems)
            + ". Render with Remotion, or change the contract."
        )


#: Faces this many times apart in size read as two different shots of people.
FACE_SIZE_RATIO = 1.35
#: Eye lines further apart than this, as a share of the frame height, make
#: the viewer's eyes jump at the cut.
EYE_LINE_SPREAD = 0.08
#: A zoom past this softens a recording that is no larger than the output.
SOFTENING_ZOOM = 1.3


def _framing_checks(edl: EDL) -> list[QACheck]:
    """Whether the speakers sit alike across each cut; advice, never a failure.

    Uses what the reframe plans measured: where the eyes are and how tall the
    face is. A range's ``zoom`` enlarges the face and leaves the eyes where
    they were, since it pushes in on them.

    A viewer compares the two sides of a cut, so that is what is compared:
    each range with the one after it, never the two extremes of the edit.
    Between two ranges of one recording a different ``zoom`` is a punch
    somebody chose (the alternation that hides a jump cut), not a framing
    fault, so their face sizes are not held against each other.
    """
    seen = {
        index: (rng.reframe.focus_y, rng.reframe.face_height * rng.zoom)
        for index, rng in enumerate(edl.ranges)
        if rng.reframe is not None
        and rng.reframe.focus_y is not None
        and rng.reframe.face_height is not None
        and rng.reframe.face_height > 0
    }
    cuts = [(index, index + 1) for index in seen if index + 1 in seen]
    if not cuts:
        return []

    def chosen_punch(a: int, b: int) -> bool:
        before, after = edl.ranges[a], edl.ranges[b]
        return (
            before.effective_video_source == after.effective_video_source
            and abs(before.zoom - after.zoom) > 1e-6
        )

    def size_ratio(cut: tuple[int, int]) -> float:
        sizes = sorted(seen[index][1] for index in cut)
        return sizes[1] / sizes[0]

    def eye_gap(cut: tuple[int, int]) -> float:
        return abs(seen[cut[0]][0] - seen[cut[1]][0])

    problems = []
    sized = [cut for cut in cuts if not chosen_punch(*cut)]
    widest = max(sized, key=size_ratio, default=None)
    if widest is not None and size_ratio(widest) > FACE_SIZE_RATIO:
        small, large = sorted(widest, key=lambda index: seen[index][1])
        wanted = min(2.0, edl.ranges[small].zoom * size_ratio(widest))
        softens = (
            f"; past {SOFTENING_ZOOM:g} the picture softens unless the recording is larger "
            "than the output"
            if wanted > SOFTENING_ZOOM
            else ""
        )
        problems.append(
            f"the face fills {seen[small][1]:.0%} of the frame height in range {small} and "
            f"{seen[large][1]:.0%} in range {large}, the next one over the cut; "
            f"`zoom: {wanted:.2f}` on the plan item of range {small} brings them together "
            f"(a zoom pushes in on the eyes{softens})"
        )
    furthest = max(cuts, key=eye_gap)
    if eye_gap(furthest) > EYE_LINE_SPREAD:
        high, low = sorted(furthest, key=lambda index: seen[index][0])
        problems.append(
            f"the eyes sit at {seen[high][0]:.0%} of the frame height in range {high} and at "
            f"{seen[low][0]:.0%} in range {low}, so they jump at the cut"
        )
    if not problems:
        faces = [size for _eyes, size in seen.values()]
        eyes = [line for line, _size in seen.values()]
        return [
            QACheck(
                name="framing between ranges",
                severity=QASeverity.INFO,
                passed=True,
                message=f"faces {min(faces):.0%}-{max(faces):.0%} of the frame height, eyes at "
                f"{min(eyes):.0%}-{max(eyes):.0%}",
            )
        ]
    return [
        QACheck(
            name="framing between ranges",
            severity=QASeverity.WARNING,
            passed=False,
            message="; ".join(problems),
        )
    ]


def _source_picture_checks(edl: EDL, workspace: Workspace) -> list[QACheck]:
    """A warning per recording too small or too compressed to fill the output well.

    Advice for the next recording, never a failure: the picture is as good as
    its source, and the remedy is the original file, not a filter.
    """
    from social_video.edl.picture import edit_source_notes
    from social_video.errors import SocialVideoError

    if not workspace.source_manifest.is_file():
        return []
    try:
        sources = load_artifact(SourceManifest, workspace.source_manifest)
        infos = [probe(sources.by_id(r.effective_video_source).resolved_path()) for r in edl.ranges]
    except (SocialVideoError, OSError, KeyError):
        return []  # a missing recording is reported by the checks that need it
    return [
        QACheck(
            name=f"source picture: {name}",
            severity=QASeverity.WARNING,
            passed=False,
            message="; ".join(notes),
        )
        for name, notes in sorted(edit_source_notes(edl, infos).items())
    ]


def stage_qa(
    output: Path,
    edl: EDL,
    workspace: Workspace,
    *,
    captions: CaptionTrack | None = None,
    attempt: int = 1,
    sheets: bool = True,
    platforms: list[str] | None = None,
) -> QAReport:
    caption_problem: str | None = None
    if captions is None and edl.captions:
        captions, caption_problem = resolve_caption_track(Path(edl.captions))
    report = check_render(output, edl, captions=captions, attempt=attempt)
    sync = _sync_against_base(output, workspace)
    if sync is not None:
        report.checks.append(sync)
    report.checks.extend(_source_picture_checks(edl, workspace))
    report.checks.extend(_framing_checks(edl))
    if caption_problem:
        report.checks.append(
            QACheck(
                name="caption QA data available",
                severity=QASeverity.ERROR,
                passed=False,
                message=caption_problem,
            )
        )
    elif edl.captions:
        report.checks.append(
            QACheck(
                name="caption QA data available",
                severity=QASeverity.INFO,
                passed=True,
                message="structured caption JSON was loaded",
            )
        )
    if sheets:
        boundaries = Timeline(edl).cut_boundaries()
        # Only generate stills where a check actually flagged something, or at
        # the cuts, rather than sampling the whole timeline.
        flagged = [c.at for c in report.checks if not c.passed and c.at is not None]
        ending_starts = [
            c.at for c in report.checks if c.name == "ending visual continuity" and c.at is not None
        ]
        targets = sorted({round(t, 2) for t in (*boundaries, *flagged, *ending_starts)})[:12]
        if targets:
            made = boundary_sheets(output, targets, workspace.qa)
            report.artifacts.extend(str(path) for path in made)
            log.info("wrote %d diagnostic sheet(s) to %s", len(made), workspace.qa)
        privacy_targets: set[float] = set()
        timeline = Timeline(edl)
        for sl in timeline.slices:
            limit = sl.range.max_visual_source_time
            if limit is None:
                continue
            at = sl.output_start + max(
                0.0, (limit - sl.range.effective_video_start) / sl.range.speed
            )
            privacy_targets.update(
                {
                    max(0.0, at - 0.25),
                    max(0.0, at - 0.04),
                    at,
                    at + 0.04,
                    at + 0.25,
                    max(0.0, timeline.duration - 1.0),
                    timeline.duration,
                }
            )
        if privacy_targets:
            privacy_dir = workspace.qa / "privacy-review"
            made = boundary_sheets(output, sorted(privacy_targets), privacy_dir, window=0.04)
            report.artifacts.extend(str(path) for path in made)
        ending_sheet = contact_sheet(
            output,
            workspace.qa / "ending-contact-sheet.png",
            start=max(0.0, probe(output).duration - 10.0),
            columns=5,
            rows=4,
            tile_width=240,
        )
        report.artifacts.append(str(ending_sheet))
        # The hook decides whether anything after it is watched, so it gets the
        # same dense treatment the ending already had.
        opening_sheet = contact_sheet(
            output,
            workspace.qa / "opening-contact-sheet.png",
            start=0.0,
            end=min(3.0, probe(output).duration),
            columns=5,
            rows=2,
            tile_width=240,
        )
        report.artifacts.append(str(opening_sheet))
    contract_for_platform = (
        load_artifact(BrandContract, workspace.brand_contract)
        if workspace.brand_contract.is_file()
        else None
    )
    configured = contract_for_platform.target_platforms if contract_for_platform else []
    requested = platforms or configured
    if requested:
        from social_video.profiles import load_platform
        from social_video.qa.platform import platform_checks

        info = probe(output)
        for name in requested:
            report.checks.extend(
                platform_checks(
                    load_platform(name),
                    duration=info.duration,
                    width=info.video.width if info.video else None,
                    height=info.video.height if info.video else None,
                    contract=contract_for_platform,
                )
            )
    save_artifact(report, workspace.qa / "qa-report.json")
    save_artifact(report, workspace.technical_qa)
    if workspace.brand_contract.is_file():
        from social_video.qa.brand import check_brand

        contract = load_artifact(BrandContract, workspace.brand_contract)
        manifest_path = workspace.renders / f"{output.stem}.manifest.json"
        render_manifest = load_artifact(RenderManifest, manifest_path)
        brand_report = check_brand(
            output,
            contract,
            render_manifest,
            accepted_deviations=set(edl.accepted_qa_warnings),
        )
        save_artifact(brand_report, workspace.brand_qa)
    record_stage(
        workspace,
        "qa",
        {"passed": report.passed, "status": report.status, "attempt": attempt},
    )
    return report


def anchor_workspace_reactions(workspace: Workspace, edl: EDL) -> list[str]:
    """Put the motion plan's word-anchored graphics and shakes on their words; say what moved."""
    from social_video.motion.anchors import anchor_to_words

    if not workspace.motion_plan.is_file():
        return []
    plan = load_artifact(MotionPlan, workspace.motion_plan)
    anchored, notes = anchor_to_words(
        plan, _caption_json(None, edl), duration=edl.total_duration, edl=edl
    )
    if notes:
        save_artifact(anchored, workspace.motion_plan)
    return notes


def workspace_label_problems(
    workspace: Workspace, edl: EDL, plan: MotionPlan | None = None
) -> list[str]:
    """Labels of the motion plan too long for the scene frame's tab, as the render measures."""
    from social_video.motion.layout import label_fit_problems

    if not workspace.brand_contract.is_file():
        return []
    if plan is None:
        if not workspace.motion_plan.is_file():
            return []
        plan = load_artifact(MotionPlan, workspace.motion_plan)
    contract = load_artifact(BrandContract, workspace.brand_contract)
    return label_fit_problems(plan, contract, width=edl.output_width, height=edl.output_height)


def workspace_word_anchors(workspace: Workspace, edl: EDL) -> list[str]:
    """The second each word-anchored graphic of the motion plan starts at, and why there."""
    from social_video.motion.anchors import describe_anchors

    if not workspace.motion_plan.is_file():
        return []
    plan = load_artifact(MotionPlan, workspace.motion_plan)
    return describe_anchors(plan, _caption_json(None, edl), edl)


def _caption_json(captions: Path | None, edl: EDL) -> CaptionTrack | None:
    """The structured caption track beside a render's caption file, if there is one."""
    source = captions or (Path(edl.captions) if edl.captions else None)
    if source is None:
        return None
    path = source.with_suffix(".json")
    return load_artifact(CaptionTrack, path) if path.is_file() else None


def _drawn_caption_style(contract: BrandContract, track: CaptionTrack | None) -> CaptionStyle:
    """The caption style this track is drawn with: the contract's, or a story's."""
    if track is not None and track.origin == "story":
        from social_video.editorial.story import contract_story_style

        return contract_story_style(contract)
    return contract.brand.captions


def _effect_evidence(plan: MotionPlan) -> list[dict]:
    """Each picture effect drawn; the unmasked ones say so."""
    from social_video.schemas.motion import UNMASKED_EFFECTS

    return [
        {
            "type": effect.type.value,
            "start": effect.start,
            "end": effect.end,
            **({"mask": "none"} if effect.type in UNMASKED_EFFECTS else {}),
        }
        for effect in plan.effects
    ]


#: The ending is the last this many seconds of the edit.
ENDING_WINDOW_S = 3.0


def _ending_evidence(plan: MotionPlan, duration: float) -> dict:
    """What the render drew at its end: a teaser, an end card, a call to action."""
    window = max(0.0, duration - ENDING_WINDOW_S)

    def drawn(kind: MotionElementType) -> bool:
        return any(e.type is kind and e.end > window for e in plan.elements)

    teaser = drawn(MotionElementType.END_TEASER)
    card = drawn(MotionElementType.END_CARD)
    return {
        "overlay": teaser,
        "end_card": card,
        "cta": drawn(MotionElementType.CTA),
        "window_s": ENDING_WINDOW_S,
    }


def _hook_title_evidence(plan: MotionPlan) -> dict:
    for element in plan.elements:
        if element.type is MotionElementType.HOOK_TITLE:
            return {"start": element.start, "end": element.end, "text": element.text}
    return {}


def _icon_evidence(plan: MotionPlan) -> list[dict]:
    """Each icon drawn, with the set, version, licence, source and file hash."""
    from social_video.motion.icons import icon_evidence, icon_file

    return [
        icon_evidence(element.icon, icon_file(element.icon), element.start)
        for element in plan.elements
        if element.type is MotionElementType.ICON and element.icon
    ]


def _sticker_evidence(plan: MotionPlan) -> list[dict]:
    from social_video.motion.stickers import emoji_font

    font = emoji_font()
    found: list[dict] = []
    for element in plan.elements:
        if element.type is not MotionElementType.STICKER:
            continue
        if element.emoji is not None and element.animated_emoji:
            from social_video.motion.animated_emoji import CREDIT, LICENCE, require_name

            found.append(
                {
                    "at": element.start,
                    "emoji": element.emoji,
                    "animation": require_name(element.emoji),
                    "source": "Noto Animated Emoji (Google)",
                    "licence": LICENCE,
                    "credit": CREDIT,
                }
            )
        elif element.emoji is not None and font is not None:
            found.append({"at": element.start, **font.evidence(element.emoji)})
        elif element.image_asset is not None:
            found.append({"at": element.start, "image": element.image_asset})
    return found


def _sync_against_base(output: Path, workspace: Workspace) -> QACheck | None:
    """Hold a composited render's A/V sync to the base render it was drawn over."""
    from social_video.qa.av_sync import measure_sync, sync_check

    manifest_path = workspace.renders / f"{output.stem}.manifest.json"
    if not manifest_path.is_file():
        return None
    manifest = load_artifact(RenderManifest, manifest_path)
    if not manifest.base_render or Path(manifest.output).resolve() != output.resolve():
        return None
    base = Path(manifest.base_render)
    if not base.is_file():
        return QACheck(
            name="audio/video sync against base",
            severity=QASeverity.WARNING,
            passed=False,
            message=f"the base render {base} is gone, so sync cannot be measured; re-render",
        )
    busy: list[tuple[float, float]] = []
    if workspace.motion_plan.is_file():
        plan = load_artifact(MotionPlan, workspace.motion_plan)
        busy += [(p.start, p.end) for p in plan.punch_ins]
        busy += [(t.at - t.duration / 2, t.at + t.duration / 2) for t in plan.transitions]
        # A full-frame card hides the picture there is to compare.
        busy += [
            (e.start, e.end)
            for e in plan.elements
            if e.type in (MotionElementType.END_CARD, MotionElementType.HOOK_CARD)
        ]
    return sync_check(measure_sync(base, output, fps=manifest.frame_rate, busy=busy))


def resolve_caption_track(caption_source: Path) -> tuple[CaptionTrack | None, str | None]:
    """Resolve JSON directly or the structured peer of SRT/ASS for QA."""
    suffix = caption_source.suffix.casefold()
    if suffix not in {".json", ".srt", ".ass"}:
        return None, f"unsupported caption artifact for QA: {caption_source}"
    if suffix != ".json" and not caption_source.is_file():
        return None, f"configured caption artifact is missing: {caption_source}"
    json_path = caption_source if suffix == ".json" else caption_source.with_suffix(".json")
    if not json_path.is_file():
        return (
            None,
            f"caption QA data is missing: {json_path}; the configured {suffix} "
            "artifact cannot be checked",
        )
    track = load_artifact(CaptionTrack, json_path)
    if suffix != ".json":
        text = caption_source.read_text(encoding="utf-8", errors="replace")
        derived_count = (
            text.count("-->")
            if suffix == ".srt"
            else sum(line.startswith("Dialogue:") for line in text.splitlines())
        )
        if derived_count != len(track.cues):
            return (
                None,
                f"caption artifacts are inconsistent: {caption_source} has "
                f"{derived_count} cue(s), {json_path} has {len(track.cues)}",
            )
    return track, None


def run_edit(
    source: Path,
    workspace: Workspace,
    *,
    profile_name: str = "talking-head",
    brand_name: str = "default",
    quality: str = "final",
    options: TranscriptionOptions | None = None,
    backend: str | None = None,
    goal: str = "",
    reframe: ReframeMode | None = None,
    skip_captions: bool = False,
    force: bool = False,
) -> tuple[Path, QAReport]:
    """The whole talking-head pipeline, end to end."""
    profile = load_profile(profile_name)
    brand = load_workspace_brand(workspace, brand_name)

    manifest = stage_ingest(source, workspace)
    transcript = stage_transcribe(
        source,
        workspace,
        options=options or TranscriptionOptions(),
        backend=backend,
        force=force,
    )
    scene_cuts = stage_analyze(source, workspace)
    plan = stage_plan(transcript, workspace, profile, goal=goal)
    edl = stage_compile(plan, transcript, workspace, profile, reframe=reframe)
    edl = stage_reframe(edl, manifest, workspace, scene_cuts=scene_cuts)

    track: CaptionTrack | None = None
    caption_file: Path | None = None
    if profile.captions_enabled and not skip_captions:
        track, caption_file = stage_captions(transcript, edl, workspace, brand)

    output = stage_render(
        edl, manifest, workspace, quality=quality, captions=caption_file, music_variant=True
    )
    report = stage_qa(output, edl, workspace, captions=track)
    return output, report


def load_workspace_artifacts(
    workspace: Workspace,
) -> tuple[SourceManifest, EDL]:
    """Read back what a previous stage wrote."""
    manifest = load_artifact(SourceManifest, workspace.source_manifest)
    edl = load_artifact(EDL, workspace.edl)
    return manifest, edl
