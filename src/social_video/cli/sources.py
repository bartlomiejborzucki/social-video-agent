"""The recordings a workspace knows about."""

from __future__ import annotations

from pathlib import Path

import typer
from rich.markup import escape

from social_video.cli._apps import sources_app
from social_video.cli._common import _guard, console


@sources_app.command("add")
def sources_add(
    files: list[Path] = typer.Argument(..., help="Recordings to add; they remain immutable."),
    workspace_dir: Path = typer.Option(..., "--workspace", "-w"),
    source_id: str | None = typer.Option(
        None, "--id", help="Id plans and EDLs use for it (one file only). Default: file stem."
    ),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Add recordings to an existing workspace's source manifest.

    Probes and fingerprints each file. Transcripts, plans and workflow state
    are left as they are; transcribe a new recording with `transcribe -w`.
    """
    from social_video.edl.picture import weak_source_notes
    from social_video.ffmpeg.probe import probe
    from social_video.paths import normalize_user_path
    from social_video.schemas.base import load_artifact, save_artifact
    from social_video.schemas.source import SourceManifest
    from social_video.sources import add_source
    from social_video.workspace.layout import Workspace

    ws = Workspace.at(workspace_dir)

    def run():
        if source_id is not None and len(files) != 1:
            raise ValueError("--id names one file; add several files without it")
        if not ws.exists:
            raise ValueError(f"no workspace at {ws.root}; start one with `workflow init`")
        manifest = (
            load_artifact(SourceManifest, ws.source_manifest)
            if ws.source_manifest.is_file()
            else SourceManifest()
        )
        results = []
        for file in files:
            path = normalize_user_path(file, must_exist=True)
            manifest, entry, status = add_source(manifest, path, source_id=source_id)
            results.append((entry, status, weak_source_notes(probe(path))))
        save_artifact(manifest, ws.source_manifest)
        return results

    results = _guard(run)
    if as_json:
        console.print_json(
            data={
                "manifest": str(ws.source_manifest),
                "sources": [
                    {
                        "id": e.id,
                        "path": e.path,
                        "status": status,
                        "fingerprint": e.fingerprint,
                        "picture_notes": notes,
                    }
                    for e, status, notes in results
                ],
            }
        )
        return
    for entry, status, notes in results:
        console.print(f"[green]{status}[/green] {escape(entry.id)}  {escape(entry.path)}")
        for note in notes:
            console.print(f"  [yellow]picture[/yellow] {escape(note)}", soft_wrap=True)
    console.print(f"written {ws.source_manifest}", soft_wrap=True)


@sources_app.command("list")
def sources_list(
    workspace_dir: Path = typer.Option(..., "--workspace", "-w"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """List the workspace's recordings and whether each has a transcript."""
    from social_video.schemas.base import load_artifact
    from social_video.schemas.source import SourceManifest
    from social_video.workspace.layout import Workspace

    ws = Workspace.at(workspace_dir)
    manifest = _guard(lambda: load_artifact(SourceManifest, ws.source_manifest))
    rows = [
        {
            "id": e.id,
            "path": e.path,
            "duration": round(e.duration, 3),
            "video": bool(e.video_codec),
            "audio_tracks": e.audio_tracks,
            "transcript": ws.transcript_for(e.id).is_file(),
        }
        for e in manifest.sources
    ]
    if as_json:
        console.print_json(data={"sources": rows})
        return
    for row in rows:
        kind = ("video" if row["video"] else "") + (" audio" if row["audio_tracks"] else "")
        mark = "transcribed" if row["transcript"] else "-"
        console.print(
            f"  {escape(row['id']):24} {row['duration']:8.2f}s  {kind.strip():12} {mark}"
            f"  {escape(row['path'])}",
            soft_wrap=True,
        )


@sources_app.command("takes")
def sources_takes(
    source: Path = typer.Argument(..., help="A raw recording; it remains immutable."),
    workspace_dir: Path | None = typer.Option(None, "--workspace", "-w"),
    profile: str = typer.Option("talking-head", "--profile", "-p"),
    model: str = typer.Option(
        "base", "--model", help="Transcription model; a quick one is enough to tell takes apart."
    ),
    language: str | None = typer.Option(None, "--language"),
    audio_track: int = typer.Option(0, "--audio-track"),
    backend: str | None = typer.Option(None, "--backend"),
    min_pause: float = typer.Option(
        1.2, "--min-pause", min=0.3, max=10.0, help="A pause this long (s) ends a take."
    ),
    sheet: bool = typer.Option(
        True, "--sheet/--no-sheet", help="Write a contact sheet, one frame per take."
    ),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Split a raw recording into its takes, before a plan is written.

    Transcribes it (a workspace transcript already there is used as it is),
    splits it at long pauses, marks the stumbles inside each take and the
    takes that say the same lines again, and draws one frame per take with its
    time. Nothing is planned or cut.
    """
    from social_video.editorial.takes import split_takes
    from social_video.ffmpeg.probe import probe
    from social_video.imaging import contact_sheet
    from social_video.paths import normalize_user_path
    from social_video.pipeline import stage_transcribe
    from social_video.profiles import load_profile
    from social_video.transcribe.base import TranscriptionOptions
    from social_video.workspace.layout import Workspace

    path = _guard(lambda: normalize_user_path(source, must_exist=True))
    ws = Workspace.at(workspace_dir) if workspace_dir else Workspace.for_source(path)
    prof = _guard(lambda: load_profile(profile))
    options = TranscriptionOptions(model=model, language=language, audio_track=audio_track)

    def run():
        transcript = stage_transcribe(path, ws, options=options, backend=backend)
        takes = split_takes(transcript, prof, min_pause=min_pause)
        image = None
        if sheet and takes and probe(path).video is not None:
            image = ws.root / "takes" / f"{transcript.source_id}-takes.png"
            moments = [
                (min(t.start + 0.3, t.end), f"take {t.number}" + (" !" if t.marks else ""))
                for t in takes
            ]
            colours = [
                (200, 50, 50) if t.marks else (200, 140, 0) if t.again_in else None for t in takes
            ]
            contact_sheet(path, moments, image, colours=colours)
        return transcript, takes, image

    transcript, takes, image = _guard(run)
    if as_json:
        console.print_json(
            data={
                "source": transcript.source_id,
                "transcript_model": transcript.provider_model,
                "takes": [t.to_dict() for t in takes],
                "contact_sheet": str(image) if image else None,
            }
        )
        return
    if not takes:
        console.print("no words heard: nothing to split into takes")
        return
    for take in takes:
        again = []
        if take.again_of is not None:
            again.append(f"says take {take.again_of} again")
        if take.again_in is not None:
            again.append(f"said again in take {take.again_in}")
        note = f"  [yellow]{escape('; '.join(again))}[/yellow]" if again else ""
        console.print(
            f"take {take.number:>2}  {take.start:7.2f}-{take.end:7.2f}s "
            f"({take.duration:5.1f}s){note}",
            soft_wrap=True,
        )
        console.print(f"   {escape(take.text[:160])}", soft_wrap=True)
        for mark in take.marks:
            console.print(f"   [red]stumble[/red] {escape(mark)}", soft_wrap=True)
    if image is not None:
        console.print(f"contact sheet -> [green]{image}[/green]", soft_wrap=True)
