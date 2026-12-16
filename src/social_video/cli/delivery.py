"""Covers, platform checks, QA, delivery and editorial review."""

from __future__ import annotations

import json
from pathlib import Path

import typer
from rich.markup import escape
from rich.table import Table

from social_video.cli._apps import (
    app,
)
from social_video.cli._common import _guard, _print_qa, console, err_console


@app.command()
def cover(
    workspace_dir: Path = typer.Argument(..., help="Edit workspace."),
    title: str | None = typer.Option(None, "--title", help="Headline drawn on the cover."),
    subtitle: str | None = typer.Option(None, "--subtitle"),
    from_brief: bool = typer.Option(
        False, "--from-brief", help="Take the title and subtitle from the brief's Okładka."
    ),
    plate: Path | None = typer.Option(
        None, "--plate", help="Generated background plate. Defaults to the recorded cover plate."
    ),
    frame_at: float | None = typer.Option(
        None, "--frame-at", help="Take the background from the finished video at this second."
    ),
    layouts: list[str] = typer.Option(
        ["bottom"],
        "--layout",
        help="bottom, top, boxed or number. Repeat to draw several side by side for review.",
    ),
    figure: str | None = typer.Option(
        None, "--figure", help="The big figure the number layout draws, e.g. 3 or -40%."
    ),
    output: Path | None = typer.Option(None, "--output", "-o"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Compose the cover still: brand typography over a real frame or a plate."""
    from social_video.cover import CoverStyle, compare_covers, compose_cover, extract_frame
    from social_video.schemas.base import load_artifact, save_artifact
    from social_video.schemas.config import BrandContract
    from social_video.schemas.visuals import VisualAssets, VisualKind
    from social_video.workspace.layout import Workspace

    ws = Workspace.at(workspace_dir)
    if from_brief:
        from social_video.schemas.brief import Brief

        if not ws.brief.is_file():
            err_console.print("[red]error:[/red] no brief; run `brief import` first")
            raise typer.Exit(1)
        brief = _guard(lambda: load_artifact(Brief, ws.brief))
        title = title or brief.cover_title or None
        subtitle = subtitle or brief.cover_subtitle or None
    if not title:
        err_console.print("[red]error:[/red] the cover needs --title, or --from-brief")
        raise typer.Exit(1)
    contract = (
        _guard(lambda: load_artifact(BrandContract, ws.brand_contract))
        if ws.brand_contract.is_file()
        else None
    )
    style = CoverStyle.from_contract(contract) if contract else CoverStyle()
    if plate is None and frame_at is None and ws.visual_assets.is_file():
        assets = _guard(lambda: load_artifact(VisualAssets, ws.visual_assets))
        plate = next(
            (
                Path(item.path)
                for item in assets.visuals
                if item.kind is VisualKind.COVER_PLATE and Path(item.path).is_file()
            ),
            None,
        )
    frame: Path | None = None
    if plate is None:
        # A real frame of the speaker is the honest default, and on a host with
        # no image API it is the only one.
        source = ws.final / "final.mp4"
        if not source.is_file():
            source = ws.previews / "preview.mp4"
        if not source.is_file():
            err_console.print(
                "[red]error:[/red] no rendered video to take a cover frame from; "
                "render first, or pass --plate"
            )
            raise typer.Exit(1)
        frame_at = frame_at if frame_at is not None else 0.5
        frame = _guard(lambda: extract_frame(source, frame_at, ws.cache / "cover-frame.jpg"))
    chosen = list(dict.fromkeys(layouts))
    if len(chosen) > 1:
        # A review, not a decision: nothing is recorded as the cover.
        if output is not None:
            err_console.print("[red]error:[/red] --output takes one layout")
            raise typer.Exit(1)
        designs = [
            _guard(
                lambda layout=layout: compose_cover(
                    ws.assets / "covers" / f"cover-{layout}.jpg",
                    title=title,
                    subtitle=subtitle,
                    style=style,
                    plate=plate,
                    frame=frame,
                    frame_at=frame_at,
                    layout=layout,  # type: ignore[arg-type]
                    figure=figure if layout == "number" else None,
                )
            )
            for layout in chosen
        ]
        sheet = _guard(lambda: compare_covers(designs, ws.qa / "cover-sheet.png"))
        if as_json:
            console.print_json(
                json.dumps(
                    {
                        "covers": [d.model_dump(mode="json", exclude_none=True) for d in designs],
                        "sheet": str(sheet),
                    }
                )
            )
            return
        for d in designs:
            safe = "" if d.grid_safe is not False else "  [yellow]outside the grid crop[/yellow]"
            console.print(f"[green]{d.layout:7}[/green] {d.path}{safe}", soft_wrap=True)
        console.print(f"[green]sheet[/green]   {sheet}", soft_wrap=True)
        console.print("Pick one and run `cover` again with that single --layout.")
        return
    target = output or ws.cover
    design = _guard(
        lambda: compose_cover(
            target,
            title=title,
            subtitle=subtitle,
            style=style,
            plate=plate,
            frame=frame,
            frame_at=frame_at,
            layout=chosen[0],  # type: ignore[arg-type]
            figure=figure,
        )
    )
    _guard(lambda: save_artifact(design, ws.cover_design))
    if as_json:
        console.print_json(design.to_json())
        return
    console.print(
        f"[green]cover[/green] {design.path} ({design.layout}, {design.background})",
        soft_wrap=True,
    )
    if design.grid_safe is False:
        console.print(
            "  [yellow]warning[/yellow] the title leaves the 3:4 crop a profile grid shows"
        )


@app.command()
def platforms(
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """List publishing destinations and the feed UI they are expected to cover."""
    from social_video.profiles import available_platforms, load_platform

    specs = [load_platform(name) for name in available_platforms()]
    if as_json:
        console.print_json(
            json.dumps([spec.model_dump(mode="json", exclude={"schema_version"}) for spec in specs])
        )
        return
    table = Table(title="platforms", box=None, padding=(0, 2))
    for column in ("name", "reserved bottom", "reserved right", "max", "recommended"):
        table.add_column(column)
    for spec in specs:
        table.add_row(
            spec.name,
            f"{spec.reserved_bottom_pct:.0f}%",
            f"{spec.reserved_right_pct:.0f}%",
            f"{spec.max_duration:.0f}s",
            f"{spec.recommended_max_duration:.0f}s",
        )
    console.print(table)
    console.print(
        "[dim]Reserved zones are conservative estimates of the feed UI, not published "
        "specifications. Edit the JSON to correct them.[/dim]"
    )


@app.command()
def qa(
    workspace_dir: Path = typer.Argument(..., help="Workspace to check."),
    target: Path | None = typer.Option(None, "--output", help="File to inspect."),
    platform: list[str] | None = typer.Option(
        None, "--platform", help="Also check safe zones and limits for this platform; repeatable."
    ),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Inspect a rendered file against its EDL."""
    from social_video.pipeline import load_workspace_artifacts, stage_qa
    from social_video.workspace.layout import Workspace

    ws = Workspace.at(workspace_dir)
    _, edl = _guard(lambda: load_workspace_artifacts(ws))
    if target is None:
        candidates = [
            video
            for video in sorted(ws.final.glob("*.mp4")) + sorted(ws.previews.glob("*.mp4"))
            if not video.stem.endswith("-no-music")
        ]
        if not candidates:
            err_console.print(f"[red]error:[/red] no rendered video found in {ws.root}")
            raise typer.Exit(1)
        target = candidates[0]

    report = _guard(lambda: stage_qa(target, edl, ws, platforms=platform or None))
    if as_json:
        console.print_json(report.to_json())
        raise typer.Exit(0 if report.passed else 1)
    _print_qa(report)
    raise typer.Exit(0 if report.passed else 1)


@app.command()
def deliver(
    workspace_dir: Path = typer.Argument(..., help="Completed edit workspace."),
    output: Path | None = typer.Option(None, "--output", "-o", help="Durable destination."),
    with_captions: bool = typer.Option(False, "--with-captions"),
    no_captions: bool = typer.Option(False, "--no-captions"),
    srt: bool = typer.Option(False, "--srt"),
    vtt: bool = typer.Option(False, "--vtt"),
    poster: bool = typer.Option(False, "--poster", help="Raw frame grab."),
    cover: bool = typer.Option(False, "--cover", help="Composed cover still."),
    publish: bool = typer.Option(False, "--publish", help="Validated publish.json."),
    platform: list[str] | None = typer.Option(
        None, "--platform", help="Check delivered video against this platform; repeatable."
    ),
    resolution: list[str] | None = typer.Option(
        None, "--resolution", help="Additional WIDTHxHEIGHT variant; repeatable."
    ),
    language: list[str] | None = typer.Option(
        None,
        "--language",
        help="Also deliver a variant with captions in this language (repeat); "
        "needs `captions apply` first. With --srt/--vtt, its sidecars too.",
    ),
    first_frame_note: str = typer.Option(
        "",
        "--first-frame-note",
        help="One sentence on what frame 0 shows, written after looking at it.",
    ),
    hook_variants: bool = typer.Option(
        False, "--hook-variants", help="Also deliver the full-length `motion variants` renders."
    ),
    max_size_mb: float | None = typer.Option(
        None,
        "--max-size-mb",
        help="Keep every delivered video under this many MB (e.g. 30): a larger one is "
        "re-encoded in two passes, its audio copied untouched.",
    ),
    name: str | None = typer.Option(
        None,
        "--name",
        help="What the delivered videos are called before -FINAL (NAME-FINAL.mp4). "
        "Default: the edit's name, else the first recording's id.",
    ),
    music_variants: bool = typer.Option(
        True,
        "--music-variants/--one-audio",
        help="With a music bed in the edit, also deliver NAME-FINAL-no-music.mp4 for a "
        "platform where the sound is added in the app. --one-audio delivers the bed only.",
    ),
    review_copy: bool = typer.Option(
        False,
        "--review-copy",
        help="A set for a person to watch before approving: the latest render with and "
        "without music, captions as SRT, within --max-size-mb, named NAME-REVIEW. "
        "Completes no stage.",
    ),
    description_template: bool = typer.Option(
        False,
        "--description-template",
        help="Write publish.template.md in the workspace: the post description's parts in "
        "order, filled only from the hook title, captions and config, the rest as "
        "[[placeholders]]. Alone, it delivers nothing.",
    ),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Create immutable Stage 5 variants and a verified delivery manifest."""
    from social_video.delivery import deliver_workspace
    from social_video.paths import normalize_user_path
    from social_video.workspace.layout import Workspace

    if description_template:
        from social_video.publish_template import write_template

        written = _guard(lambda: write_template(Workspace.at(workspace_dir)))
        console.print(f"[green]template[/green] {written}", soft_wrap=True)
        deliverable = (
            with_captions, no_captions, srt, vtt, poster, cover, publish, resolution,
            language, hook_variants,
        )  # fmt: skip
        if not any(deliverable):
            return

    destination = _guard(lambda: normalize_user_path(output)) if output else None
    if review_copy and not any((with_captions, srt, vtt, poster)):
        # The whole set unless the review asks for parts of it.
        with_captions = True
        srt = _has_caption_data(Workspace.at(workspace_dir))
    manifest = _guard(
        lambda: deliver_workspace(
            Workspace.at(workspace_dir),
            destination,
            with_captions=with_captions,
            no_captions=no_captions,
            srt=srt,
            vtt=vtt,
            poster=poster,
            cover=cover,
            publish=publish,
            platforms=platform or None,
            resolutions=resolution,
            languages=language or None,
            first_frame_note=first_frame_note,
            max_size_mb=max_size_mb,
            hook_variants=hook_variants,
            name=name,
            music_variants=music_variants,
            review_copy=review_copy,
        )
    )
    if as_json:
        console.print_json(manifest.to_json())
    else:
        what = "review copy" if manifest.review_copy else "delivered"
        console.print(f"[green]{what}[/green] {manifest.destination}")
        for item in manifest.items:
            if item.kind == "video":
                console.print(f"  {Path(item.path).name}", soft_wrap=True)
        manifest_path = Path(manifest.destination) / (
            "review-manifest.json" if manifest.review_copy else "delivery-manifest.json"
        )
        console.print(f"[green]manifest[/green] {manifest_path}")
        for note in manifest.posting_notes:
            console.print(f"[cyan]posting[/cyan] {note}", soft_wrap=True)


@app.command("apply-editorial-qa")
def apply_editorial_review(
    workspace_dir: Path = typer.Argument(..., help="Workspace containing qa-editorial.json."),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Apply only the supervising editor's validated fixes to edl.json."""
    from social_video.editorial.review import apply_editorial_qa_artifacts
    from social_video.schemas.base import load_artifact, save_artifacts_atomically
    from social_video.schemas.captions import CaptionTrack
    from social_video.schemas.config import BrandContract
    from social_video.schemas.editorial_qa import EditorialQA
    from social_video.schemas.edl import EDL
    from social_video.workspace.layout import Workspace

    ws = Workspace.at(workspace_dir)
    edl = _guard(lambda: load_artifact(EDL, ws.edl))
    review = _guard(lambda: load_artifact(EditorialQA, ws.editorial_qa))
    caption_path = Path(edl.captions).with_suffix(".json") if edl.captions else None
    captions = (
        _guard(lambda: load_artifact(CaptionTrack, caption_path))
        if caption_path and caption_path.is_file()
        else None
    )
    style = (
        _guard(lambda: load_artifact(BrandContract, ws.brand_contract))
        if ws.brand_contract.is_file()
        else None
    )
    updated, updated_captions, updated_style, changed = _guard(
        lambda: apply_editorial_qa_artifacts(edl, review, captions=captions, style=style)
    )
    if changed:
        changes = {fix.artifact.value for fix in review.fixes}
        writes = {}
        if "edl" in changes:
            writes[ws.edl] = updated
        if "captions" in changes and updated_captions is not None and caption_path is not None:
            writes[caption_path] = updated_captions
        if "style" in changes and updated_style is not None:
            writes[ws.brand_contract] = updated_style
        _guard(lambda: save_artifacts_atomically(writes))
    result = {"status": review.status.value, "changed": changed, "edl": str(ws.edl)}
    if as_json:
        console.print_json(json.dumps(result))
    else:
        verb = "updated" if changed else "approved without changes"
        console.print(f"[green]{verb}[/green] {ws.edl}", soft_wrap=True)


@app.command("export")
def export_timeline(
    workspace_dir: Path = typer.Argument(..., help="Workspace with edl.json and sources."),
    formats: list[str] = typer.Option(
        [], "--format", "-f", help="fcpxml, xmeml (Premiere), otio or edl (CMX 3600). Default: all."
    ),
    output: Path | None = typer.Option(None, "--output", "-o", help="Directory to write to."),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Write the edit as an NLE timeline for Premiere, Resolve, Final Cut or OTIO.

    The cuts travel; crops, captions, graphics and audio processing do not, and
    every such omission is listed.
    """
    from social_video.export import FORMATS, build_export_timeline, write_export
    from social_video.pipeline import load_workspace_artifacts
    from social_video.workspace.layout import Workspace

    ws = Workspace.at(workspace_dir)
    chosen = formats or list(FORMATS)

    def run():
        unknown = [f for f in chosen if f not in FORMATS]
        if unknown:
            raise ValueError(
                f"unknown export format(s) {', '.join(unknown)}; expected {', '.join(FORMATS)}"
            )
        manifest, edl = load_workspace_artifacts(ws)
        timeline = build_export_timeline(edl, manifest)
        paths = [write_export(timeline, fmt, output or ws.exports) for fmt in chosen]
        return timeline, paths

    timeline, paths = _guard(run)
    if as_json:
        console.print_json(
            data={
                "files": [str(p) for p in paths],
                "notes": timeline.notes,
                "fps": str(timeline.fps),
            }
        )
        return
    for path in paths:
        console.print(f"[green]written[/green] {path}", soft_wrap=True)
    if timeline.notes:
        console.print("\n[bold]Not in the timeline[/bold]")
        for note in timeline.notes:
            console.print(f"  - {escape(note)}")


def _has_caption_data(workspace) -> bool:
    """Whether the edit has the caption data an SRT is written from."""
    from social_video.schemas.base import load_artifact
    from social_video.schemas.edl import EDL

    if not workspace.edl.is_file():
        return False
    edl = load_artifact(EDL, workspace.edl)
    if not edl.captions:
        return False
    return Path(edl.captions).with_suffix(".json").is_file()
