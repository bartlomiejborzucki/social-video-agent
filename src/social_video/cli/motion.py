"""Motion accents: found by the code, accepted by the agent."""

from __future__ import annotations

from pathlib import Path

import typer
from rich.markup import escape

from social_video.cli._apps import custom_app, motion_app
from social_video.cli._common import _guard, console


def _content_first(ws) -> bool:
    from social_video.schemas.base import load_artifact
    from social_video.schemas.config import BrandContract

    if not ws.brand_contract.is_file():
        return False
    return load_artifact(BrandContract, ws.brand_contract).opening.opening_policy == "content_first"


def _energy(ws):
    from social_video.motion.energy import energy_preset
    from social_video.schemas.base import load_artifact
    from social_video.schemas.config import BrandContract

    if ws.brand_contract.is_file():
        return energy_preset(load_artifact(BrandContract, ws.brand_contract).brand.motion_energy)
    return energy_preset("lively")


def _semantic_inputs(ws):
    """The project's accent words and icon dictionary, the brief's quoted lines,
    and whether the motion plan already marks the reel as sensitive."""
    import re

    from social_video.motion.icons import load_icon_dictionary
    from social_video.motion.semantic import load_accent_words
    from social_video.schemas.base import load_artifact
    from social_video.schemas.config import BrandContract
    from social_video.schemas.motion import MotionPlan

    root, icons = None, None
    if ws.brand_contract.is_file():
        contract = load_artifact(BrandContract, ws.brand_contract)
        root = Path(contract.project_root)
        if contract.brand.icon_dictionary:
            icons = load_icon_dictionary(Path(contract.brand.icon_dictionary))
    quotes: list[str] = []
    brief_path = ws.brief
    if brief_path.is_file():
        from social_video.schemas.brief import Brief

        brief = load_artifact(Brief, brief_path)
        for row in brief.rows:
            quotes += re.findall(r"[„\"“]([^”\"„“]+)[”\"“]", row.said)
            if row.voice_off_screen and row.said.strip():
                quotes.append(row.said.strip())
    tender = ws.motion_plan.is_file() and load_artifact(MotionPlan, ws.motion_plan).sensitive_topic
    return load_accent_words(root), icons, quotes, tender


def _project_moves(ws):
    """What the project asks `motion suggest` for beyond the words' meaning.

    Effects when ``motion_effects`` is ``auto``, punch-ins on its
    ``punch_in_words``, props from its library, and where the hook title ends.
    """
    from social_video.schemas.base import load_artifact
    from social_video.schemas.config import BrandContract
    from social_video.schemas.motion import MotionElementType, MotionPlan

    effects, punch_words, props, title_end = False, [], None, None
    if ws.brand_contract.is_file():
        contract = load_artifact(BrandContract, ws.brand_contract)
        effects = contract.motion_effects == "auto"
        punch_words = list(contract.punch_in_words)
        if contract.prop_library and Path(contract.prop_library).is_dir():
            from social_video.motion.props import load_props

            props = load_props(Path(contract.prop_library))
    if ws.motion_plan.is_file():
        plan = load_artifact(MotionPlan, ws.motion_plan)
        title_end = next(
            (e.end for e in plan.elements if e.type is MotionElementType.HOOK_TITLE), None
        )
    return effects, punch_words, props, title_end


@motion_app.command("suggest")
def motion_suggest(
    source: Path = typer.Argument(..., help="Source video the EDL cuts."),
    workspace_dir: Path = typer.Option(..., "--workspace", "-w"),
    energy: str | None = typer.Option(
        None, "--energy", help="calm, lively or bold (default: the contract's)."
    ),
    model: str = typer.Option("small", "--model"),
    language: str | None = typer.Option(None, "--language"),
    hook_punch: bool = typer.Option(
        False,
        "--hook-punch",
        help="Also propose a 1.16 push-in on the first key word at 1.0-1.5 s.",
    ),
    sensitive: bool = typer.Option(
        False,
        "--sensitive",
        help="The reel is about death, illness or grief: no strike, bubble, process or icon "
        "(also implied by sensitive_topic in motion-plan.json).",
    ),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """List where the edit should move -- hook card, figures, steps, punch-ins, transitions.

    Also what the words mean as they are said: a habit replaced (strike), a
    quoted line (bubble), a sequence of stages (process) and words the
    project's icon dictionary lists (icon). Sized to the energy level and
    spaced out; on a licensed music bed, punch-ins land on its beats. Nothing
    changes until you run `motion accept`.
    """
    from social_video.analysis.beats import detect_beats
    from social_video.errors import ValidationError
    from social_video.motion.energy import energy_preset
    from social_video.motion.suggest import find_accents
    from social_video.pipeline import stage_transcribe
    from social_video.schemas.base import load_artifact, save_artifact
    from social_video.schemas.edl import EDL
    from social_video.schemas.transcript import Transcript
    from social_video.transcribe.base import TranscriptionOptions
    from social_video.workspace.layout import Workspace

    ws = Workspace.at(workspace_dir)

    def run():
        if not ws.edl.is_file():
            raise ValidationError(f"no EDL at {ws.edl}; accents are placed on the cut")
        edl = load_artifact(EDL, ws.edl)
        preset = energy_preset(energy) if energy else _energy(ws)
        transcript = stage_transcribe(
            source, ws, options=TranscriptionOptions(model=model, language=language)
        )
        beats = []
        if edl.audio_bed is not None:
            beats = detect_beats(
                Path(edl.audio_bed.path),
                start_at=edl.audio_bed.start_at,
                duration=edl.total_duration,
            )
        others = {
            t.source_id: t
            for t in (load_artifact(Transcript, p) for p in sorted(ws.transcripts.glob("*.json")))
            if t.source_id != transcript.source_id
        }
        opening = None
        if ws.source_manifest.is_file():
            from social_video.motion.opening import opening_in_point
            from social_video.schemas.source import SourceManifest

            heard = {transcript.source_id: transcript, **others}
            opening = opening_in_point(
                edl, load_artifact(SourceManifest, ws.source_manifest), heard
            )
        words, icons, quotes, tender = _semantic_inputs(ws)
        effects, punch_words, props, title_end = _project_moves(ws)
        found = find_accents(
            transcript, edl, preset, beats=beats, content_first=_content_first(ws),
            transcripts=others, opening=opening, hook_punch=hook_punch,
            accent_words=words, icons=icons, quotes=quotes, sensitive=sensitive or tender,
            effects=effects, punch_words=punch_words, props=props, hook_title_end=title_end,
        )  # fmt: skip
        save_artifact(found, ws.accent_candidates)
        return found

    found = _guard(run)
    if as_json:
        console.print_json(found.to_json())
        return
    console.print(f"energy [bold]{found.energy}[/bold]{' , on the beat' if found.on_beat else ''}")
    for c in found.candidates:
        move = (
            "element"
            if c.element
            else "punch-in"
            if c.punch_in
            else "framing"
            if c.range_zoom
            else "in-point"
            if c.range_start
            else "effect"
            if c.effect
            else "transition"
        )
        what = c.element.type.value if c.element else c.effect.type.value if c.effect else move
        colour = "green" if c.confidence == "high" else "yellow"
        console.print(
            f"  {c.id}  [{colour}]{c.confidence:6}[/{colour}] {c.kind.value:10} {what:10} "
            f"@{c.at:6.2f}s  {escape(c.reason)}"
        )
    console.print(f"\n[green]written[/green] {ws.accent_candidates}", soft_wrap=True)


@motion_app.command("accept")
def motion_accept(
    ids: list[str] = typer.Argument(None, help="Accent ids, e.g. acc-001 acc-004."),
    workspace_dir: Path = typer.Option(..., "--workspace", "-w"),
    kind: list[str] = typer.Option([], "--kind", help="Accept every accent of this kind."),
    confidence: str | None = typer.Option(None, "--confidence"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Add the chosen accents to motion-plan.json."""
    from social_video.errors import ValidationError
    from social_video.motion.suggest import accept_accents, apply_range_starts, apply_range_zooms
    from social_video.schemas.base import load_artifact, save_artifact, save_artifacts_atomically
    from social_video.schemas.edl import EDL
    from social_video.schemas.motion import AccentCandidateSet, MotionPlan
    from social_video.schemas.plan import EditPlan
    from social_video.workspace.layout import Workspace

    ws = Workspace.at(workspace_dir)

    def run():
        if not ws.accent_candidates.is_file():
            raise ValidationError(f"no accents at {ws.accent_candidates}; run `motion suggest`")
        found = load_artifact(AccentCandidateSet, ws.accent_candidates)
        chosen = list(ids or []) + [
            c.id
            for c in found.candidates
            if c.kind.value in kind and (confidence is None or c.confidence == confidence)
        ]
        if not chosen and kind and not ids:
            return None, []
        jumps = [c for c in found.candidates if c.id in chosen and c.range_zoom is not None]
        starts = [c for c in found.candidates if c.id in chosen and c.range_start is not None]
        skipped: list[str] = []
        if jumps or starts:
            edl = load_artifact(EDL, ws.edl)
            edit = load_artifact(EditPlan, ws.edit_plan) if ws.edit_plan.is_file() else None
            edl, edit, notes = apply_range_zooms(edl, edit, jumps)
            edl, edit, more_notes = apply_range_starts(edl, edit, starts)
            notes += more_notes
            writes = {ws.edl: edl, **({ws.edit_plan: edit} if edit is not None else {})}
            save_artifacts_atomically(writes)
            skipped += notes
        plan = load_artifact(MotionPlan, ws.motion_plan) if ws.motion_plan.is_file() else None
        updated, more = accept_accents(plan, found, chosen)
        save_artifact(updated, ws.motion_plan)
        return updated, skipped + more

    updated, skipped = _guard(run)
    if as_json:
        console.print_json(
            data={
                "elements": len(updated.elements) if updated else 0,
                "punch_ins": len(updated.punch_ins) if updated else 0,
                "transitions": len(updated.transitions) if updated else 0,
                "skipped": skipped,
            }
        )
        return
    if updated is None:
        console.print("No accents of that kind.")
        return
    console.print(
        f"motion plan: {len(updated.elements)} graphic(s), {len(updated.punch_ins)} punch-in(s), "
        f"{len(updated.transitions)} transition(s) -> [green]{ws.motion_plan}[/green]",
        soft_wrap=True,
    )
    for line in skipped:
        applied = " on plan item " in line or " start at " in line
        mark = "[green]applied[/green]" if applied else "[yellow]note[/yellow]"
        console.print(f"  {mark} {escape(line)}", soft_wrap=True)


@motion_app.command("sfx")
def motion_sfx(
    library_dir: Path | None = typer.Argument(
        None, help="Your folder of sound effects; omit it for the built-in CC0 set."
    ),
    workspace_dir: Path = typer.Option(..., "--workspace", "-w"),
    licensed: bool = typer.Option(
        False,
        "--licensed",
        help="Accepted for compatibility; effects no longer need a rights declaration.",
        hidden=True,
    ),
    gain_db: float = typer.Option(-10.0, "--gain-db"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Put a whoosh under each transition and a pop under each graphic."""
    from social_video.motion.sfx import builtin_library, sync_sfx
    from social_video.schemas.base import load_artifact, save_artifact
    from social_video.schemas.edl import EDL
    from social_video.schemas.motion import MotionPlan
    from social_video.workspace.layout import Workspace

    ws = Workspace.at(workspace_dir)

    def run():
        edl = load_artifact(EDL, ws.edl)
        plan = load_artifact(MotionPlan, ws.motion_plan)
        directory = library_dir if library_dir is not None else builtin_library()
        updated, added = sync_sfx(edl, plan, directory, gain_db=gain_db)
        save_artifact(updated, ws.edl)
        return added

    added = _guard(run)
    if as_json:
        console.print_json(data=[effect.model_dump(mode="json") for effect in added])
        return
    for effect in added:
        console.print(f"  [{effect.at:6.2f}s] {Path(effect.path).name}  {escape(effect.reason)}")
    console.print(f"\n{len(added)} effect(s) added to [green]{ws.edl}[/green]", soft_wrap=True)


@motion_app.command("variants")
def motion_variants(
    texts: list[str] = typer.Option(
        [], "--text", help="Text axis: one opening line per variant (repeat)."
    ),
    workspace_dir: Path = typer.Option(..., "--workspace", "-w"),
    axis: str | None = typer.Option(
        None,
        "--axis",
        help="What the variants change: text (the opening line) or first_shot (the first "
        "range). Default: inferred from the other options.",
    ),
    from_brief: bool = typer.Option(
        False,
        "--from-brief",
        help="Text axis: the brief's first on-screen text and first spoken sentence.",
    ),
    first_shots: list[str] = typer.Option(
        [], "--first-shot", help="First-shot axis: SOURCE:START-END for one variant (repeat)."
    ),
    pickups: list[str] = typer.Option(
        [],
        "--pickup",
        help="First-shot axis: a variant no footage can open, recorded as a pickup to "
        "film; not rendered.",
    ),
    hypotheses: list[str] = typer.Option(
        [], "--hypothesis", help="What each variant tests, one per variant, in order."
    ),
    only: list[str] = typer.Option(
        [], "--only", help="Render recorded variants again by name (e.g. --full --only a)."
    ),
    seconds: float = typer.Option(
        6.0, "--seconds", min=1.0, help="Preview length; ignored with --full."
    ),
    full: bool = typer.Option(False, "--full", help="Render full length instead of a preview."),
    quality: str | None = typer.Option(
        None, "--quality", help="Default: final with --full, preview otherwise."
    ),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Render opening variants that change one thing, with what they test.

    Previews of the first seconds come first; render the chosen one with
    `--full --only NAME`. A text line that is not said word for word appears
    as on-screen text and never as a caption, and text variants must share
    one audio track. Word for word means within the first caption: a said
    line that runs into the second is on-screen text. The set, with each
    variant's hypothesis, changes and shared elements, is
    `analysis/hook-variants.json`; each axis also keeps its own,
    `hook-variants-AXIS.json`, so `--axis text --only a` finds the text set
    after a first-shot run.
    """
    from social_video.errors import ValidationError
    from social_video.motion.hook_variants import VariantAxis
    from social_video.motion.variant_service import VariantRequest, make_variants
    from social_video.workspace.layout import Workspace

    ws = Workspace.at(workspace_dir)

    def run():
        try:
            chosen_axis = VariantAxis(axis) if axis else None
        except ValueError:
            raise ValidationError(
                f"unknown axis {axis!r}; expected one of " + ", ".join(a.value for a in VariantAxis)
            ) from None
        request = VariantRequest(
            axis=chosen_axis, texts=list(texts), from_brief=from_brief,
            first_shots=list(first_shots), pickups=list(pickups), hypotheses=list(hypotheses),
            only=list(only), seconds=None if full else seconds,
            quality=quality or ("final" if full else "preview"),
        )  # fmt: skip
        return make_variants(ws, request)

    result, notes = _guard(run)
    if as_json:
        payload = result.model_dump(mode="json", exclude_none=True)
        payload["notes"] = notes
        console.print_json(data=payload)
        return
    console.print(f"[bold]axis[/bold] {result.axis.value}")
    for variant in result.variants:
        file = variant.full or variant.preview
        if variant.needs_pickup:
            console.print(f"[yellow]pickup[/yellow] {variant.name}: {escape(variant.needs_pickup)}")
        else:
            console.print(f"[green]rendered[/green] {variant.name} -> {file}", soft_wrap=True)
        if variant.hypothesis:
            console.print(f"  tests   {escape(variant.hypothesis)}")
        for change in variant.changes:
            console.print(
                f"  changes {escape(change.element)}: {escape(change.before or '-')} -> "
                f"{escape(change.after)}"
            )
        if variant.shared:
            console.print(f"  shared  {escape(', '.join(variant.shared))}")
        for warning in variant.warnings:
            console.print(f"  [yellow]check[/yellow]   {escape(warning)}")
    for note in notes:
        console.print(f"[yellow]note[/yellow] {escape(note)}")
    console.print(f"[dim]{escape(result.comparison_caveat)}[/dim]")


@motion_app.command("sheet")
def motion_review_sheet(
    workspace_dir: Path = typer.Option(..., "--workspace", "-w"),
    video: Path | None = typer.Option(
        None, "--video", help="Render to review (default: the latest final or preview)."
    ),
) -> None:
    """One labelled frame per graphic, punch-in and transition, for Stage 3 review."""
    from social_video.motion.film import load_registry
    from social_video.motion.review import motion_sheet
    from social_video.schemas.base import load_artifact
    from social_video.schemas.motion import MotionPlan
    from social_video.workspace.layout import Workspace

    ws = Workspace.at(workspace_dir)
    from social_video.workflow.service import latest_render

    target = video or latest_render(ws) or ws.previews / "preview.mp4"
    films = [
        (s.start_in_output + min(0.6, s.duration * 0.5), f"motion film {s.scene_id}")
        for s in load_registry(ws).segments
    ]
    verdicts = None
    if ws.motion_qa.is_file():
        from social_video.qa.motion import moment_verdicts
        from social_video.schemas.qa import QAReport

        report = load_artifact(QAReport, ws.motion_qa)
        verdicts = lambda moments: moment_verdicts(moments, report)  # noqa: E731
    path = _guard(
        lambda: motion_sheet(
            target,
            load_artifact(MotionPlan, ws.motion_plan),
            ws.qa / "motion-sheet.png",
            extra=films,
            verdicts=verdicts,
        )
    )
    console.print(f"[green]written[/green] {path}", soft_wrap=True)


@motion_app.command("labels")
def motion_labels(
    workspace_dir: Path = typer.Option(..., "--workspace", "-w"),
    replace: bool = typer.Option(
        False, "--replace", help="Drop every label the plan has, not only the scenes' own."
    ),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Write one label per scene of the edit, from the `beat` of its ranges.

    The edit plan names each passage's scene. This puts those names into
    motion-plan.json as labels, timed by the compiled edit, so nobody works
    the output times out by hand. Labels with other texts are kept unless
    --replace; run it again after a recompile (labels named after a beat are
    also re-pinned by `compile`).
    """
    from social_video.motion.layout import labels_from_beats
    from social_video.schemas.base import load_artifact, save_artifact
    from social_video.schemas.edl import EDL
    from social_video.schemas.motion import MotionElementType, MotionPlan
    from social_video.workspace.layout import Workspace

    ws = Workspace.at(workspace_dir)

    def run():
        if not ws.edl.is_file():
            raise ValueError(f"no edl.json in {ws.root}; compile the edit first")
        edl = load_artifact(EDL, ws.edl)
        made, skipped = labels_from_beats(edl)
        if not made:
            raise ValueError(
                "no range of the edit has a beat to name a scene by; give the kept items "
                "of edit-plan.json a `beat` and compile again"
            )
        plan = (
            load_artifact(MotionPlan, ws.motion_plan)
            if ws.motion_plan.is_file()
            else MotionPlan(rationale="Scene labels from the edit's beats.")
        )
        named = {label.text.casefold() for label in made}
        kept = [
            e
            for e in plan.elements
            if e.type is not MotionElementType.LABEL
            or (not replace and e.text.casefold() not in named)
        ]
        updated = plan.model_copy(
            update={"elements": sorted([*kept, *made], key=lambda e: e.start)}
        )
        written = MotionPlan.model_validate(updated.model_dump())
        from social_video.pipeline import workspace_label_problems

        if problems := workspace_label_problems(ws, edl, written):
            raise ValueError(
                "a scene's name is too long for the scene frame's title tab, so the render "
                "would refuse it; shorten the beat in edit-plan.json and compile again: "
                + "; ".join(problems)
            )
        save_artifact(written, ws.motion_plan)
        return made, skipped

    made, skipped = _guard(run)
    if as_json:
        console.print_json(
            data={
                "motion_plan": str(ws.motion_plan),
                "labels": [{"text": e.text, "start": e.start, "end": e.end} for e in made],
                "skipped": skipped,
            }
        )
        return
    for label in made:
        console.print(f"  [{label.start:6.2f}-{label.end:6.2f}] {escape(label.text)}")
    for line in skipped:
        console.print(f"[yellow]skipped[/yellow] {escape(line)}", soft_wrap=True)
    console.print(f"{len(made)} label(s) -> [green]{ws.motion_plan}[/green]", soft_wrap=True)


@motion_app.command("qa")
def motion_qa(
    workspace_dir: Path = typer.Option(..., "--workspace", "-w"),
    video: Path | None = typer.Option(
        None,
        "--video",
        help="Render to measure faces on (default: the latest render, or its base).",
    ),
    faces: bool = typer.Option(True, "--faces/--no-faces", help="Measure faces under graphics."),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Measure every graphic: time to read it, captions and faces it covers, rhythm."""
    from social_video.errors import ValidationError
    from social_video.motion.film import load_registry
    from social_video.qa.motion import check_motion, faces_from_video
    from social_video.schemas.base import load_artifact, save_artifact
    from social_video.schemas.captions import CaptionTrack
    from social_video.schemas.config import BrandContract
    from social_video.schemas.edl import EDL
    from social_video.schemas.motion import MotionPlan
    from social_video.workflow.service import review_frames
    from social_video.workspace.layout import Workspace

    ws = Workspace.at(workspace_dir)

    def run():
        if not ws.edl.is_file():
            raise ValidationError(f"no EDL at {ws.edl}")
        edl = load_artifact(EDL, ws.edl)
        plan = load_artifact(MotionPlan, ws.motion_plan) if ws.motion_plan.is_file() else None
        contract = (
            load_artifact(BrandContract, ws.brand_contract) if ws.brand_contract.is_file() else None
        )
        track = None
        if edl.captions and Path(edl.captions).with_suffix(".json").is_file():
            track = load_artifact(CaptionTrack, Path(edl.captions).with_suffix(".json"))
        placed: list[str] = []
        if plan is not None:
            from social_video.motion.anchors import anchor_to_words, describe_anchors

            plan, _notes = anchor_to_words(plan, track, duration=edl.total_duration, edl=edl)
            placed = describe_anchors(plan, track, edl)
        # The latest render's Remotion base has no graphics over the faces.
        frames = video or review_frames(ws)
        provider, note = None, "--no-faces"
        if faces:
            if frames.is_file():
                try:
                    provider = faces_from_video(frames)
                except Exception as exc:  # no model offline, an unreadable file
                    note = f"face detection unavailable ({exc})"
            else:
                note = f"no render at {frames}"
        report = check_motion(
            edl, plan, contract, output=str(frames), captions=track,
            film_segments=load_registry(ws).segments, faces=provider, faces_note=note,
        )  # fmt: skip
        save_artifact(report, ws.motion_qa)
        return report, placed

    report, placed = _guard(run)
    if as_json:
        console.print_json(report.to_json())
        return
    for line in placed:
        console.print(f"  [cyan]word[/cyan] {escape(line)}", soft_wrap=True)
    for check in report.checks:
        mark = "[green]ok[/green]  " if check.passed else "[yellow]warn[/yellow]"
        console.print(f"  {mark} {escape(check.name)}: {escape(check.message)}", soft_wrap=True)
    console.print(f"[green]written[/green] {ws.motion_qa}", soft_wrap=True)


@custom_app.command("init")
def motion_custom_init(
    component: str = typer.Argument(..., help="The component's id, e.g. evening-clock."),
    workspace_dir: Path = typer.Option(..., "--workspace", "-w"),
    force: bool = typer.Option(False, "--force", help="Replace an existing component."),
) -> None:
    """Write a component template to motion/custom/ID.tsx, with the props it receives."""
    import re

    from social_video.errors import ValidationError
    from social_video.motion.custom import TEMPLATE, component_path
    from social_video.workspace.layout import Workspace

    ws = Workspace.at(workspace_dir)

    def run():
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", component):
            raise ValidationError(f"{component!r}: use lowercase letters, digits and dashes")
        path = component_path(ws.root, component)
        if path.exists() and not force:
            raise ValidationError(f"{path} exists; pass --force to replace it")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(TEMPLATE, encoding="utf-8")
        return path

    path = _guard(run)
    console.print(f"[green]written[/green] {path}", soft_wrap=True)


@custom_app.command("check")
def motion_custom_check(
    component: str = typer.Argument(..., help="The component's id."),
    workspace_dir: Path = typer.Option(..., "--workspace", "-w"),
    video: Path | None = typer.Option(
        None, "--video", help="Render to preview over (default: the base render or preview)."
    ),
    render: bool = typer.Option(True, "--render/--no-render", help="Render its range."),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Check a component (imports, forbidden calls, tsc) and render its range to qa/."""
    from social_video.errors import ValidationError
    from social_video.motion.custom import check_components, preview_component
    from social_video.schemas.base import load_artifact
    from social_video.schemas.motion import MotionPlan
    from social_video.workspace.layout import Workspace

    ws = Workspace.at(workspace_dir)

    def run():
        if not ws.motion_plan.is_file():
            raise ValidationError(f"no motion plan at {ws.motion_plan}")
        plan = load_artifact(MotionPlan, ws.motion_plan)
        mine = [e for e in plan.elements if e.component == component]
        if not mine:
            raise ValidationError(f"no custom element with component {component!r} in the plan")
        checked = check_components(plan.model_copy(update={"elements": mine}), ws.root)
        problems = checked.problems.get(component, [])
        preview = None
        if not problems and render:
            preview = preview_component(ws, plan, mine[0], video=video)
        return problems, preview

    problems, preview = _guard(run)
    if as_json:
        console.print_json(
            data={"component": component, "ok": not problems, "problems": problems,
                  "preview": str(preview) if preview else None}
        )  # fmt: skip
        if problems:
            raise typer.Exit(1)
        return
    if problems:
        for problem in problems:
            console.print(f"  [red]refused[/red] {escape(problem)}", soft_wrap=True)
        console.print(f"{component}: left out of the render until fixed")
        raise typer.Exit(1)
    console.print(f"[green]ok[/green] {component}: imports, calls and types pass")
    if preview is not None:
        console.print(f"[green]written[/green] {preview}", soft_wrap=True)
