"""Inspect, transcribe and plan: everything before the first render."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import typer
from rich.markup import escape
from rich.table import Table

from social_video.cli._apps import (
    app,
)
from social_video.cli._common import _guard, console, err_console


@app.command()
def inspect(
    source: Path = typer.Argument(..., help="Video or audio file to inspect."),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """Probe a source file and report what it actually is."""
    from social_video.edl.picture import bits_per_pixel, weak_source_notes
    from social_video.ffmpeg.probe import probe

    info = _guard(lambda: probe(source))
    video = info.video
    notes = weak_source_notes(info)
    density = bits_per_pixel(info)
    payload = {
        "path": str(info.path),
        "duration": round(info.duration, 3),
        "size_bytes": info.size_bytes,
        "format": info.format_name,
        "video": None
        if video is None
        else {
            "codec": video.codec,
            "stored_size": [video.width, video.height],
            "display_size": list(video.display_size),
            "rotation": video.rotation,
            "frame_rate": video.frame_rate,
            "fps": round(video.fps_float, 4),
            "pix_fmt": video.pix_fmt,
            "is_portrait": video.is_portrait,
            "is_hdr": video.is_hdr,
            "bit_rate": video.bit_rate,
            "bits_per_pixel": None if density is None else round(density, 3),
        },
        "picture_notes": notes,
        "audio_tracks": [
            {
                "index": a.index,
                "codec": a.codec,
                "channels": a.channels,
                "sample_rate": a.sample_rate,
                "language": a.language,
            }
            for a in info.audio
        ],
    }
    if as_json:
        console.print_json(json.dumps(payload))
        return

    console.print(f"[bold]{info.path.name}[/bold]")
    console.print(f"  duration     {info.duration:.2f}s")
    if video:
        w, h = video.display_size
        console.print(f"  video        {video.codec} {w}x{h} @ {video.fps_float:.3f} fps")
        if video.rotation:
            console.print(
                f"  rotation     {video.rotation}deg "
                f"(stored {video.width}x{video.height}, displays {w}x{h})"
            )
        console.print(f"  orientation  {'portrait' if video.is_portrait else 'landscape'}")
        if video.is_hdr:
            console.print(f"  [yellow]HDR[/yellow]        {video.color_transfer}")
        for note in notes:
            console.print(f"  [yellow]picture[/yellow]      {note}", soft_wrap=True)
    if not info.audio:
        console.print("  [red]audio        none - this cannot be transcribed[/red]")
    for a in info.audio:
        lang = f" [{a.language}]" if a.language else ""
        console.print(f"  audio {a.index}      {a.codec} {a.channels}ch {a.sample_rate}Hz{lang}")
    if len(info.audio) > 1:
        console.print(
            "  [yellow]note[/yellow]         multiple audio tracks; pick one with --audio-track"
        )


@app.command()
def transcribe(
    source: Path = typer.Argument(..., help="Video or audio file."),
    workspace_dir: Path | None = typer.Option(
        None, "--workspace", "-w", help="Workspace directory (default: <source dir>/edit)."
    ),
    backend: str | None = typer.Option(None, "--backend", help="Transcription backend."),
    model: str = typer.Option("small", "--model", help="Model size for local backends."),
    language: str | None = typer.Option(
        None, "--language", help="ISO code, e.g. en or pl. Omit to auto-detect."
    ),
    audio_track: int = typer.Option(0, "--audio-track", help="Zero-based audio track."),
    no_vad: bool = typer.Option(False, "--no-vad", help="Disable voice-activity filtering."),
    diarize: bool = typer.Option(
        False, "--diarize", help="Label who speaks when (diarize extra and your own HF_TOKEN)."
    ),
    speakers: int | None = typer.Option(None, "--speakers", help="Known number of speakers."),
    force: bool = typer.Option(False, "--force", help="Re-transcribe even if cached."),
    refine: list[str] | None = typer.Option(
        None,
        "--refine",
        help="Re-transcribe only START-END seconds (repeatable), usually with --model "
        "large-v3, and splice those words into the workspace transcript.",
    ),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """Transcribe a source locally. Cached on source content plus options.

    Words the sound contradicts -- longer than 1.2 s, or with silence inside --
    are listed with a ready --refine span for each passage.
    """
    from social_video.analysis.speech import recording_quiet_spans
    from social_video.paths import normalize_user_path
    from social_video.pipeline import repack_workspace
    from social_video.transcribe.base import TranscriptionOptions
    from social_video.transcribe.quality import assess_transcript
    from social_video.transcribe.service import parse_span, refine_transcript, transcribe_source
    from social_video.workspace.layout import Workspace

    ws = Workspace.at(workspace_dir) if workspace_dir else Workspace.for_source(source)
    options = TranscriptionOptions(
        language=language,
        model=model,
        vad=not no_vad,
        audio_track=audio_track,
        diarize=diarize,
        num_speakers=speakers,
    )
    refined = []
    if refine:
        spans = [_guard(lambda text=text: parse_span(text)) for text in refine]
        for start, end in spans:
            refined.append(
                _guard(
                    lambda start=start, end=end: refine_transcript(
                        source, ws, start, end, options=options, backend_name=backend
                    )
                )
            )
        transcript = refined[-1].transcript
        _guard(lambda: repack_workspace(ws))
    else:
        transcript = _guard(
            lambda: transcribe_source(
                source, ws, options=options, backend_name=backend, force=force
            )
        )
    path = ws.transcript_for(transcript.source_id, audio_track)
    quiet = recording_quiet_spans(normalize_user_path(source), track=audio_track)
    quality = assess_transcript(transcript, requested_language=language, quiet=quiet)

    if as_json:
        console.print_json(
            json.dumps(
                {
                    "transcript": str(path),
                    "provider": transcript.provider,
                    "model": transcript.provider_model,
                    "language": transcript.language,
                    "words": len(transcript.words),
                    "duration": transcript.duration,
                    "word_timestamps_reliable": transcript.has_word_timestamps,
                    "speakers": transcript.speakers,
                    "quality": quality.to_dict(),
                    "refined": [
                        {
                            "removed": " ".join(t.text for t in r.removed),
                            "added": " ".join(t.text for t in r.added),
                        }
                        for r in refined
                    ],
                },
                ensure_ascii=False,
            )
        )
        return

    for result in refined:
        console.print(f"[green]refined[/green] {transcript.source_id}")
        console.print(f"  was        {escape(' '.join(t.text for t in result.removed))}")
        console.print(f"  now        {escape(' '.join(t.text for t in result.added))}")
    if refined:
        console.print(f"  written    {path}", soft_wrap=True)
        for warning in quality.warnings:
            console.print(f"  [yellow]warning[/yellow]    {escape(warning)}")
        return
    console.print(f"[green]transcribed[/green] {transcript.source_id}")
    console.print(f"  backend    {transcript.provider} / {transcript.provider_model}")
    console.print(f"  language   {transcript.language}")
    console.print(f"  words      {len(transcript.words)}")
    console.print(f"  written    {path}", soft_wrap=True)
    if not transcript.has_word_timestamps and transcript.words:
        console.print(
            "  [yellow]warning[/yellow]    word timings look evenly distributed rather than "
            "aligned; cuts may not land on word boundaries"
        )
    for warning in quality.warnings:
        console.print(f"  [yellow]warning[/yellow]    {escape(warning)}")
    if quality.suggested_model:
        console.print(f"  [yellow]retry[/yellow]      --model {quality.suggested_model} --force")


@app.command()
def pack(
    workspace_dir: Path = typer.Argument(..., help="Workspace or project directory."),
    silence: float = typer.Option(0.5, "--silence", help="Gap that starts a new phrase."),
    max_words: int = typer.Option(28, "--max-words", help="Cap on words per phrase."),
) -> None:
    """Build the compact transcript the agent reads."""
    from social_video.schemas.base import load_artifact
    from social_video.schemas.transcript import Transcript
    from social_video.transcript.pack import pack_transcripts
    from social_video.workspace.layout import Workspace

    ws = Workspace.at(workspace_dir)
    files = sorted(ws.transcripts.glob("*.json"))
    if not files:
        err_console.print(
            f"[red]no transcripts in {ws.transcripts}[/red]\n"
            f"Run `social-video-agent transcribe <source>` first."
        )
        raise typer.Exit(1)

    transcripts = [load_artifact(Transcript, f) for f in files]
    document = _guard(
        lambda: pack_transcripts(
            transcripts, silence=silence, max_words=max_words, output=ws.packed_transcript
        )
    )
    # The document contains literal `[start-end]` ranges, so markup must be off,
    # and paths must not be hard-wrapped: an agent copies them verbatim.
    console.print(document, markup=False, highlight=False, soft_wrap=True)
    err_console.print(f"[green]written[/green] {ws.packed_transcript}", soft_wrap=True)


@app.command()
def profiles(
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """List the available output profiles and brand profiles."""
    from social_video.profiles import (
        available_brands,
        available_profiles,
        load_brand,
        load_profile,
    )

    out: dict[str, Any] = {
        "profiles": [
            {
                "name": n,
                "description": load_profile(n).description,
                "size": [load_profile(n).width, load_profile(n).height],
                "reframe": load_profile(n).default_reframe,
            }
            for n in available_profiles()
        ],
        "brands": [
            {"name": n, "description": load_brand(n).description} for n in available_brands()
        ],
    }
    if as_json:
        console.print_json(json.dumps(out))
        return
    table = Table(title="output profiles", box=None, padding=(0, 2))
    table.add_column("name")
    table.add_column("size")
    table.add_column("reframe")
    table.add_column("description", overflow="fold")
    for p in out["profiles"]:
        table.add_row(
            p["name"], f"{p['size'][0]}x{p['size'][1]}", p["reframe"], escape(p["description"])
        )
    console.print(table)
    brands = Table(title="brand profiles", box=None, padding=(0, 2))
    brands.add_column("name")
    brands.add_column("description", overflow="fold")
    for b in out["brands"]:
        brands.add_row(b["name"], escape(b["description"]))
    console.print(brands)


@app.command()
def plan(
    source: Path = typer.Argument(..., help="Source video."),
    workspace_dir: Path | None = typer.Option(None, "--workspace", "-w"),
    profile: str = typer.Option("talking-head", "--profile", "-p"),
    goal: str = typer.Option("", "--goal", help="What this edit is for."),
    model: str = typer.Option("small", "--model", help="Transcription model size."),
    language: str | None = typer.Option(None, "--language"),
    audio_track: int = typer.Option(
        0, "--audio-track", help="Zero-based audio track. See `inspect`."
    ),
    backend: str | None = typer.Option(None, "--backend"),
    force: bool = typer.Option(False, "--force", help="Re-transcribe even if cached."),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Write a mechanical first-pass edit plan for the agent to revise.

    This removes only what can be found from timing: dead air, isolated filler,
    and immediately repeated phrases. Decisions about meaning are yours.
    """
    from social_video.pipeline import stage_plan, stage_transcribe
    from social_video.profiles import load_profile
    from social_video.transcribe.base import TranscriptionOptions
    from social_video.workspace.layout import Workspace

    ws = Workspace.at(workspace_dir) if workspace_dir else Workspace.for_source(source)
    prof = _guard(lambda: load_profile(profile))
    options = TranscriptionOptions(model=model, language=language, audio_track=audio_track)
    transcript = _guard(
        lambda: stage_transcribe(source, ws, options=options, backend=backend, force=force)
    )
    result = _guard(lambda: stage_plan(transcript, ws, prof, goal=goal))

    if as_json:
        console.print_json(result.to_json())
        return
    console.print(f"[bold]{result.goal}[/bold]  (profile: {result.profile})")
    console.print(escape(result.strategy))
    console.print()
    for item in result.items:
        console.print(
            f"  [yellow]{item.action.value:6}[/yellow] "
            f"[{item.start:7.2f}-{item.end:7.2f}] {escape(item.reason)}"
        )
    if result.open_questions:
        console.print("\n[bold]Worth deciding[/bold]")
        for question in result.open_questions:
            console.print(f"  - {escape(question)}")
    console.print(f"\n[green]written[/green] {ws.edit_plan}", soft_wrap=True)


def _with_bed(edl, bed, workspace):
    """The compiled edit with the music bed its predecessor had.

    A bed is set once for the reel (`audio bed`), not for one compile of it, so
    rebuilding the cut from the plan must not silently drop the music.
    """
    if bed is None or edl.audio_bed is not None:
        return edl
    from social_video.schemas.base import save_artifact

    edl.audio_bed = bed
    save_artifact(edl, workspace.edl)
    return edl


def _with_effects(edl, old, workspace):
    """The compiled edit with `motion sfx`'s effects placed again on its new timeline."""
    if old is None or not old.sound_effects:
        return edl, []
    from social_video.motion.sfx import resync_sfx
    from social_video.schemas.base import load_artifact, save_artifact
    from social_video.schemas.motion import MotionPlan

    plan = (
        load_artifact(MotionPlan, workspace.motion_plan)
        if workspace.motion_plan.is_file()
        else None
    )
    edl, placed, notes = resync_sfx(old, edl, plan)
    if placed:
        save_artifact(edl, workspace.edl)
        notes = [
            f"{placed} sound effect(s) from `motion sfx` placed again on the new timeline",
            *notes,
        ]
    return edl, notes


@app.command("compile")
def compile_edl(
    source: Path | None = typer.Argument(
        None,
        help="Source video the plan covers. Optional with --workspace: every recording the "
        "plan keeps words from is then read from the workspace transcripts.",
    ),
    workspace_dir: Path | None = typer.Option(None, "--workspace", "-w"),
    profile: str = typer.Option("talking-head", "--profile", "-p"),
    reframe: str | None = typer.Option(
        None, "--reframe", help="fit, center, face or speaker. Default: the profile's."
    ),
    model: str = typer.Option("small", "--model", help="Transcription model size."),
    language: str | None = typer.Option(None, "--language"),
    audio_track: int = typer.Option(0, "--audio-track"),
    backend: str | None = typer.Option(None, "--backend"),
    force: bool = typer.Option(False, "--force", help="Replace an existing edl.json."),
    captions: bool | None = typer.Option(
        None,
        "--captions/--no-captions",
        help="Build the caption track from every transcript the plan uses. "
        "Default: when the workspace has a brand contract.",
    ),
    acoustic_edges: bool = typer.Option(
        True,
        "--acoustic-edges/--word-edges",
        help="Move each range's edges to where the speech is heard to start and stop "
        "(within 0.4 s of the word), plus a breath. --word-edges trusts the transcript.",
    ),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Compile edit-plan.json into edl.json, word-aligned, with accepted cuts removed.

    A plan may cut between several recordings (each item names its `source`,
    in `order`), put one recording's voice under another's picture
    (`audio_source`, `audio_start`, `audio_end`) and fix an item's framing
    (`reframe`). Every recording it keeps words from needs a transcript in this
    workspace. Captions are built from all of them as one track, and the motion
    plan's labels are pinned to the scenes the edit made.

    The source argument may be left out, or be a picture-only recording: what
    is heard comes from the transcribed recordings the plan names.

    Refuses to replace an existing edl.json without --force: it may hold
    hand-made decisions the plan does not.
    """
    from social_video.errors import ValidationError
    from social_video.pipeline import (
        anchor_workspace_reactions,
        compile_transcripts,
        load_workspace_brand,
        speech_edges,
        stage_captions,
        stage_compile,
        workspace_label_problems,
        workspace_word_anchors,
    )
    from social_video.profiles import load_profile
    from social_video.schemas.base import load_artifact
    from social_video.schemas.captions import CaptionTrack
    from social_video.schemas.edl import EDL, ReframeMode
    from social_video.schemas.plan import EditPlan
    from social_video.transcribe.base import TranscriptionOptions
    from social_video.workspace.layout import Workspace

    if source is None and workspace_dir is None:
        err_console.print("[red]error:[/red] pass the source video or --workspace")
        raise typer.Exit(1)
    if workspace_dir is not None:
        ws = Workspace.at(workspace_dir)
    else:
        assert source is not None
        ws = Workspace.for_source(source)

    def run():
        if not ws.edit_plan.is_file():
            raise ValidationError(f"no edit plan at {ws.edit_plan}; run `plan` first")
        if ws.edl.is_file() and not force:
            raise ValidationError(
                f"{ws.edl} already exists and may hold hand-made decisions; "
                "pass --force to rebuild it from the plan"
            )
        fixes = []
        bed = None
        old = None
        if ws.edl.is_file():
            try:
                old = load_artifact(EDL, ws.edl)
                bed = old.audio_bed
                if old.captions and Path(old.captions).with_suffix(".json").is_file():
                    track = load_artifact(CaptionTrack, Path(old.captions).with_suffix(".json"))
                    fixes = track.fixes
            except Exception:  # an unreadable EDL is being replaced anyway
                pass
        try:
            mode = ReframeMode(reframe) if reframe else None
        except ValueError:
            raise ValidationError(
                f"unknown reframe mode {reframe!r}; expected one of "
                + ", ".join(m.value for m in ReframeMode)
            ) from None
        prof = load_profile(profile)
        options = TranscriptionOptions(model=model, language=language, audio_track=audio_track)
        plan = load_artifact(EditPlan, ws.edit_plan)
        wanted = captions if captions is not None else ws.brand_contract.is_file()
        if plan.mode == "text_story":
            # Shots without speech: nothing to transcribe, the sentences are the brief's.
            from social_video.pipeline import stage_story

            edl, _track = stage_story(plan, ws, prof, captions=wanted)
            if wanted:
                _print_anchoring(
                    anchor_workspace_reactions(ws, edl), workspace_word_anchors(ws, edl)
                )
            edl, notes = _with_effects(_with_bed(edl, bed, ws), old, ws)
            return edl, None, [], notes
        transcript, others = compile_transcripts(plan, ws, source, options=options, backend=backend)
        edges = speech_edges(ws, [transcript, *others.values()]) if acoustic_edges else None
        fitted: list[str] = []
        edl = stage_compile(
            plan, transcript, ws, prof, reframe=mode, transcripts=others, edges=edges,
            notes=fitted,
        )  # fmt: skip
        carried = []
        if wanted:
            used = {r.effective_audio_source for r in edl.ranges}
            heard = [t for t in [transcript, *others.values()] if t.source_id in used]
            track, _ass = stage_captions(
                heard or [transcript], edl, ws, load_workspace_brand(ws), notes=fitted
            )
            carried = track.fixes
            _print_anchoring(anchor_workspace_reactions(ws, edl), workspace_word_anchors(ws, edl))
        fitted += [
            f"label too long, the render will refuse it {problem}"
            for problem in workspace_label_problems(ws, edl)
        ]
        lost = [f for f in fixes if f not in carried]
        edl, notes = _with_effects(_with_bed(edl, bed, ws), old, ws)
        return edl, edges, lost, fitted + notes

    edl, edges, lost, fitted = _guard(run)
    shifts = [shift.describe() for shift in edges.shifts] if edges else []
    warnings = [*(edges.warnings if edges else []), *fitted]
    if edl.audio_bed is not None:
        from social_video.ffmpeg.probe import probe

        track = Path(edl.audio_bed.path).expanduser()
        covers = probe(track).duration - edl.audio_bed.start_at if track.is_file() else 0.0
        if not edl.audio_bed.loop and covers + 0.05 < edl.total_duration:
            warnings.append(
                f"the music bed kept from the replaced edl.json covers {covers:.2f}s and "
                f"the edit is now {edl.total_duration:.2f}s; set a longer one with "
                f"`audio bed FILE -w {ws.root}`, or take it out with `audio bed --remove`"
            )
    warnings += [
        f"captions fix {f.old!r} -> {f.new!r} (at {f.at:.2f}s) is not in the rebuilt "
        "captions; run it again with `captions fix`"
        for f in lost
    ]
    if ws.editorial_qa.is_file():
        from social_video.editorial.review import lost_editorial_fixes
        from social_video.schemas.editorial_qa import EditorialQA

        review = _guard(lambda: load_artifact(EditorialQA, ws.editorial_qa))
        warnings += [
            f"qa-editorial fix not in the compiled EDL: {line}"
            for line in lost_editorial_fixes(edl, review)
        ]
    if acoustic_edges and edges is None:
        warnings.append(
            "edges were left on the words: a recording is missing from the source manifest"
        )
    if as_json:
        console.print_json(
            json.dumps(
                {**json.loads(edl.to_json()), "edge_shifts": shifts, "warnings": warnings},
                ensure_ascii=False,
            )
        )
        return
    for rng in edl.ranges:
        console.print(f"  [{rng.start:7.2f}-{rng.end:7.2f}] {escape(rng.reason)}")
    if shifts:
        console.print("\n[bold]Edges moved to the speech[/bold]")
        for line in shifts:
            console.print(f"  {escape(line)}", soft_wrap=True)
    for warning in warnings:
        console.print(f"[yellow]warning[/yellow] {escape(warning)}", soft_wrap=True)
    console.print(
        f"\n{len(edl.ranges)} range(s), {edl.total_duration:.2f}s -> [green]{ws.edl}[/green]",
        soft_wrap=True,
    )


def _print_anchoring(notes: list[str], placed: list[str]) -> None:
    """What moved onto its word, what to check, and where every word graphic now starts."""
    from social_video.motion.anchors import CHECK

    for note in notes:
        if note.startswith(CHECK):
            err_console.print(
                f"[yellow]check[/yellow] {escape(note[len(CHECK) :])}", soft_wrap=True
            )
        else:
            err_console.print(f"[green]anchored[/green] {escape(note)}", soft_wrap=True)
    for line in placed:
        err_console.print(f"[cyan]word[/cyan] {escape(line)}", soft_wrap=True)


@app.command()
def fetch(
    url: str = typer.Argument(..., help="Page or file URL of one recording."),
    rights: str = typer.Option(
        "",
        "--rights",
        help='Your right to edit it, in your words, e.g. "our own webinar". Required.',
    ),
    output: Path = typer.Option(Path("sources"), "--output", "-o", help="Directory to save into."),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Download one recording you have the right to edit, with its provenance.

    Needs the fetch extra. The rights statement, URL, the site's stated licence
    and the file hash are written beside the file. A URL is not permission.
    """
    from social_video.fetch import fetch_url, provenance_path

    path, record = _guard(lambda: fetch_url(url, output, rights_statement=rights))
    if as_json:
        console.print_json(
            data={
                "file": str(path),
                "provenance": str(provenance_path(path)),
                **record.model_dump(),
            }
        )
        return
    console.print(f"[green]downloaded[/green] {path}", soft_wrap=True)
    console.print(f"  provenance {provenance_path(path)}", soft_wrap=True)
    console.print(f"  licence    {record.license or 'not stated by the site'}")
    console.print(f"  your right {escape(record.rights_statement)}")
