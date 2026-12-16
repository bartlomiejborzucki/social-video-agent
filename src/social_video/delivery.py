"""Mechanical, immutable Stage 5 delivery variants."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

from social_video.captions.srt import write_srt, write_vtt
from social_video.errors import ValidationError
from social_video.ffmpeg.probe import probe
from social_video.ffmpeg.run import run_ffmpeg
from social_video.fsutil import atomic_copy, sha256_file
from social_video.motion.hook_variants import COMPARISON_CAVEAT
from social_video.pipeline import load_workspace_artifacts, stage_render
from social_video.profiles import load_platform
from social_video.qa.checks import check_render
from social_video.qa.platform import platform_checks
from social_video.schemas.base import load_artifact, save_artifact
from social_video.schemas.captions import CaptionTrack
from social_video.schemas.config import BrandContract
from social_video.schemas.delivery import DeliveryItem, DeliveryManifest
from social_video.schemas.edl import EDL
from social_video.schemas.motion import MotionPlan
from social_video.schemas.platform import PlatformSpec
from social_video.schemas.publish import PublishMetadata
from social_video.schemas.workflow import Renderer
from social_video.size_fit import fit_to_size
from social_video.workflow import load_workflow
from social_video.workspace.layout import Workspace

#: The word every delivered video carries, so the finished file is the one
#: that says so among drafts and previews in a folder.
FINAL = "FINAL"
#: The word on a review copy instead: a set to watch and comment on, not to post.
REVIEW = "REVIEW"
#: The EDL's name when nobody gave it one.
UNNAMED_EDL = "main"


def delivery_name(edl, sources, override: str | None = None) -> str:
    """What a delivery's videos are called, before ``-FINAL``.

    The name asked for, else the edit's own name, else the first recording's
    id, made safe as part of a file name on every drive the delivery may land
    on. Letters with diacritics stay; separators and punctuation become ``-``.
    """
    raw = (override or "").strip()
    if not raw and edl.name != UNNAMED_EDL:
        raw = edl.name
    if not raw and sources.sources:
        raw = sources.sources[0].id
    name = re.sub(r"[^\w.-]+", "-", raw).strip("-._")[:60].rstrip("-._")
    if override and not name:
        raise ValidationError(f"--name {override!r} leaves nothing usable in a file name")
    return name or "video"


def final_name(name: str, variant: str = "", label: str = FINAL) -> str:
    """``NAME-FINAL.mp4``, or ``NAME-FINAL-<variant>.mp4`` (``REVIEW`` for a review copy)."""
    return f"{name}-{label}{'-' + variant if variant else ''}.mp4"


def deliver_workspace(
    workspace: Workspace,
    destination: Path | None,
    *,
    with_captions: bool,
    no_captions: bool,
    srt: bool,
    vtt: bool,
    poster: bool,
    cover: bool = False,
    publish: bool = False,
    platforms: list[str] | None = None,
    resolutions: list[str] | None = None,
    languages: list[str] | None = None,
    allow_temporary: bool = False,
    first_frame_note: str = "",
    max_size_mb: float | None = None,
    hook_variants: bool = False,
    name: str | None = None,
    music_variants: bool = True,
    review_copy: bool = False,
) -> DeliveryManifest:
    """Write the delivery's files and its verified manifest.

    Videos are named ``NAME-FINAL...mp4`` (see `delivery_name`). When the edit
    has a music bed and ``music_variants`` is on, the captioned video is
    delivered twice: as approved, and without the bed, for a platform where
    the sound is added in the app.

    ``review_copy``: the same set from the latest render (the final if there
    is one, else the preview), named ``NAME-REVIEW...``, for a person to
    watch before approving. It needs no approval, completes nothing, and its
    manifest (``review-manifest.json``) never satisfies Stage 5.
    """
    manifest, edl = load_workspace_artifacts(workspace)
    name = delivery_name(edl, manifest, name)
    contract = (
        load_artifact(BrandContract, workspace.brand_contract)
        if workspace.brand_contract.is_file()
        else None
    )
    if destination is None and contract and contract.delivery_output:
        destination = Path(contract.delivery_output)
    if destination is None:
        raise ValidationError(
            "Stage 5 needs a durable --output directory or delivery_output in project config"
        )
    destination = destination.expanduser().resolve()
    if not allow_temporary and (destination == Path("/tmp") or Path("/tmp") in destination.parents):
        raise ValidationError("Stage 5 destination must be durable and cannot be under /tmp")
    destination.mkdir(parents=True, exist_ok=True)
    label = REVIEW if review_copy else FINAL
    main = destination / final_name(name, label=label)
    clean = destination / final_name(name, "no-captions")
    if review_copy:
        _refuse_review_variants(
            no_captions=no_captions, cover=cover, publish=publish, resolutions=resolutions,
            languages=languages, hook_variants=hook_variants,
        )  # fmt: skip
    approved_video = _review_source(workspace) if review_copy else workspace.final / "final.mp4"
    if not any(
        (
            with_captions, no_captions, srt, vtt, poster, cover, publish, resolutions, languages,
            hook_variants,
        )
    ):  # fmt: skip
        raise ValidationError("select at least one delivery variant")
    # An unnamed platform falls back to whatever the project config targets, so
    # a configured project gets its safe-zone checks without repeating itself.
    specs = [
        load_platform(name)
        for name in (platforms or (contract.target_platforms if contract else []))
    ]

    if max_size_mb is not None and max_size_mb <= 0:
        raise ValidationError("--max-size-mb must be positive")
    limit = round(max_size_mb * 1_000_000) if max_size_mb else None
    before = sha256_file(workspace.edl)
    caption_track, _caption_path = _captions(edl)
    items: list[DeliveryItem] = []
    workflow = load_workflow(workspace) if workspace.workflow_state.is_file() else None
    renderer = workflow.renderer if workflow else Renderer.FFMPEG
    motion_plan = (
        load_artifact(MotionPlan, workspace.motion_plan) if renderer is Renderer.REMOTION else None
    )
    attestation = workflow.remotion_license_attestation if workflow else None
    keep_audio, keep_picture = _approved_switches(workspace, approved_video.stem)

    if with_captions:
        source = approved_video
        if not source.is_file():
            raise ValidationError(f"approved final with captions does not exist: {source}")
        _copy_atomic(source, main)
        items.append(_video_item(main, edl, caption_track, destination, specs, contract, limit))
        if edl.audio_bed is not None and music_variants:
            # The same edit without its bed: where the sound is chosen in the
            # app, a bed mixed in would play under it.
            target = destination / final_name(name, "no-music", label=label)
            quiet_edl = edl.model_copy(deep=True)
            quiet_edl.audio_bed = None
            rendered_quiet = _rendered_without_music(workspace, source.stem)
            if rendered_quiet is not None:
                # Written by the same render as the approved final: the same
                # picture, so it is copied rather than rendered again.
                _copy_atomic(rendered_quiet, target)
            else:
                stage_render(
                    quiet_edl,
                    manifest,
                    workspace,
                    quality="final" if source.parent == workspace.final else "preview",
                    captions=_caption_path,
                    output=target,
                    renderer=renderer,
                    motion_plan=motion_plan,
                    remotion_license_attestation=attestation,
                    audio_cleanup=keep_audio,
                    picture_correction=keep_picture,
                    persist_artifacts=False,
                    base_name="no-music",
                )
            items.append(
                _video_item(target, quiet_edl, caption_track, destination, specs, contract, limit)
            )
    if no_captions:
        target = clean
        clean_edl = edl.model_copy(deep=True)
        clean_edl.captions = None
        stage_render(
            clean_edl,
            manifest,
            workspace,
            quality="final",
            captions=None,
            output=target,
            renderer=renderer,
            motion_plan=motion_plan,
            remotion_license_attestation=attestation,
            audio_cleanup=keep_audio,
            picture_correction=keep_picture,
        )
        items.append(_video_item(target, clean_edl, None, destination, specs, contract, limit))
    for resolution in resolutions or []:
        width, height = _parse_resolution(resolution)
        variant_edl = edl.model_copy(deep=True)
        variant_edl.output_width = width
        variant_edl.output_height = height
        target = destination / final_name(name, f"{width}x{height}")
        stage_render(
            variant_edl,
            manifest,
            workspace,
            quality="final",
            captions=_caption_path,
            output=target,
            renderer=renderer,
            motion_plan=motion_plan,
            remotion_license_attestation=attestation,
            audio_cleanup=keep_audio,
            picture_correction=keep_picture,
        )
        items.append(
            _video_item(target, variant_edl, caption_track, destination, specs, contract, limit)
        )
    if hook_variants:
        items += _hook_variant_items(
            workspace, edl, destination, specs, contract, limit, sources=manifest, name=name
        )
    for language in languages or []:
        from social_video.captions.translate import check_language, translated_paths

        paths = translated_paths(workspace.captions, edl.name, check_language(language))
        if not (paths["json"].is_file() and paths["ass"].is_file()):
            raise ValidationError(
                f"no {language} captions at {paths['json']}; translate them with "
                f"`captions translate` and `captions apply` first"
            )
        translated = load_artifact(CaptionTrack, paths["json"])
        target = destination / final_name(name, language)
        stage_render(
            edl,
            manifest,
            workspace,
            quality="final",
            captions=paths["ass"],
            output=target,
            renderer=renderer,
            motion_plan=motion_plan,
            remotion_license_attestation=attestation,
            audio_cleanup=keep_audio,
            picture_correction=keep_picture,
        )
        items.append(_video_item(target, edl, translated, destination, specs, contract, limit))
        if srt:
            written = write_srt(translated, destination / f"captions.{language}.srt")
            items.append(_file_item("captions", written, "srt"))
        if vtt:
            written = write_vtt(translated, destination / f"captions.{language}.vtt")
            items.append(_file_item("captions", written, "vtt"))
    if srt:
        if caption_track is None:
            raise ValidationError("cannot deliver SRT: structured caption JSON is missing")
        target = write_srt(caption_track, destination / "captions.srt")
        items.append(_file_item("captions", target, "srt"))
    if vtt:
        if caption_track is None:
            raise ValidationError("cannot deliver VTT: structured caption JSON is missing")
        target = write_vtt(caption_track, destination / "captions.vtt")
        items.append(_file_item("captions", target, "vtt"))
    if poster:
        source = main if main.is_file() else clean
        if not source.is_file():
            raise ValidationError("poster requires a delivered video variant")
        target = destination / "poster.jpg"
        run_ffmpeg(
            ["-y", "-ss", "0", "-i", str(source), "-frames:v", "1", "-q:v", "2", str(target)],
            desc="extract delivery poster",
            timeout=300,
        )
        items.append(_file_item("poster", target, "jpeg"))
    content_first = contract is not None and contract.opening.opening_policy == "content_first"
    # Under content first the cover always travels as its own file.
    cover = cover or (content_first and workspace.cover.is_file())
    if cover:
        if not workspace.cover.is_file():
            raise ValidationError(
                f"no composed cover at {workspace.cover}. Run `social-video-agent cover` "
                "first; a raw frame grab is what --poster is for."
            )
        target = destination / "cover.jpg"
        _copy_atomic(workspace.cover, target)
        items.append(_file_item("cover", target, "jpeg"))
    if publish:
        if not workspace.publish_metadata.is_file():
            raise ValidationError(
                f"no publishing metadata at {workspace.publish_metadata}. Write it as "
                "publish.json; titles and hashtags are editorial, not generated here."
            )
        metadata = load_artifact(PublishMetadata, workspace.publish_metadata)
        _check_publish_limits(metadata, specs)
        target = destination / "publish.json"
        save_artifact(metadata, target)
        items.append(_file_item("publish_metadata", target, "json"))

    opening = _opening(
        workspace, main, clean, items, edl, manifest, caption_track, motion_plan, contract,
        first_frame_note,
    )  # fmt: skip
    opening |= _reel_check(workspace, main, items, edl, caption_track, motion_plan, specs)
    opening |= _hook_check(workspace, main, items, caption_track)
    after = sha256_file(workspace.edl)
    if before != after:
        raise ValidationError("Stage 5 changed edl.json; delivery was aborted")
    cover_item = next((item for item in items if item.kind == "cover"), None)
    if review_copy:
        return _review_manifest(workspace, destination, before, after, items, edl, main, opening)
    result = DeliveryManifest(
        workspace=str(workspace.root),
        destination=str(destination),
        edl_path=str(workspace.edl),
        edl_sha256_before=before,
        edl_sha256_after=after,
        items=items,
        cover_path=cover_item.path if cover_item else None,
        variant_comparison_caveat=COMPARISON_CAVEAT if hook_variants else None,
        posting_notes=posting_notes(items, main, has_bed=edl.audio_bed is not None),
        **opening,
    )
    save_artifact(result, destination / "delivery-manifest.json")
    save_artifact(result, workspace.delivery_manifest)
    validate_delivery_manifest(result, require_ready=False)
    if result.opening_ready is False:
        raise ValidationError(
            "the delivery is not ready: the opening breaks the content-first rule. Fix: "
            + "; ".join(result.opening_issues)
            + f". Report: {workspace.analysis / 'opening-qa.md'}"
        )
    return result


def _hook_variant_items(
    workspace: Workspace,
    edl,
    destination: Path,
    specs,
    contract,
    limit: int | None,
    sources=None,
    name: str = "video",
) -> list[DeliveryItem]:
    """Full-length opening variants from `motion variants`, each with its own opening QA."""
    from social_video.motion.film import load_registry
    from social_video.motion.hook_variants import load_variant_set
    from social_video.motion.variant_service import registry_path, variant_dir
    from social_video.qa.opening import check_opening
    from social_video.schemas.config import OpeningPolicy

    found = load_variant_set(registry_path(workspace))
    whole = [v for v in (found.variants if found else []) if v.full and Path(v.full).is_file()]
    if found is None or not whole:
        raise ValidationError(
            "no full-length opening variants to deliver; render the chosen one with "
            "`motion variants --full --only NAME`"
        )
    policy = contract.opening if contract else OpeningPolicy(opening_policy="free")
    items = []
    for variant in whole:
        target = destination / final_name(name, f"hook-{variant.name}")
        _copy_atomic(Path(variant.full), target)
        own_captions = Path(variant.captions) if variant.captions else None
        if own_captions is None and (workspace.captions / f"hook-{variant.name}.json").is_file():
            own_captions = workspace.captions / f"hook-{variant.name}.json"
        track = load_artifact(CaptionTrack, own_captions) if own_captions else None
        if track is None and edl.captions and Path(edl.captions).with_suffix(".json").is_file():
            track = load_artifact(CaptionTrack, Path(edl.captions).with_suffix(".json"))
        variant_edl = load_artifact(EDL, Path(variant.edl)) if variant.edl else edl
        plan_path = Path(variant.motion_plan) if variant.motion_plan else workspace.motion_plan
        plan = load_artifact(MotionPlan, plan_path) if plan_path.is_file() else None
        item = _video_item(target, variant_edl, track, destination, specs, contract, limit)
        report = check_opening(
            target, variant_edl, plan, track, policy, sources=sources,
            film_segments=load_registry(workspace).segments,
            analysis_dir=variant_dir(workspace, found.axis, variant.name),
        )  # fmt: skip
        if report.ready is False:
            raise ValidationError(
                f"opening variant {variant.name} breaks the content-first rule: "
                + "; ".join(report.issues)
            )
        items.append(
            item.model_copy(
                update={
                    "variant": variant.name,
                    "variant_text": variant.text or None,
                    "variant_axis": found.axis.value,
                    "variant_hypothesis": variant.hypothesis or None,
                    "variant_opening_ready": report.ready,
                    "variant_opening_issues": report.issues,
                }
            )
        )
    return items


def _review_source(workspace: Workspace) -> Path:
    """What a review copy is made from: the final render if there is one, else the preview."""
    for video in (workspace.final / "final.mp4", workspace.previews / "preview.mp4"):
        if video.is_file():
            return video
    raise ValidationError(
        f"no render to make a review copy from in {workspace.root}; render a preview first"
    )


def _refuse_review_variants(**asked: object) -> None:
    """A review copy is the edit as rendered: nothing that is made only after approval."""
    refused = [f"--{key.replace('_', '-')}" for key, value in asked.items() if value]
    if refused:
        raise ValidationError(
            "a review copy carries the rendered edit, its copy without music and its "
            f"captions; {', '.join(refused)} come after approval, in the real delivery"
        )


def _review_manifest(
    workspace: Workspace,
    destination: Path,
    before: str,
    after: str,
    items: list[DeliveryItem],
    edl,
    main: Path,
    opening: dict,
) -> DeliveryManifest:
    """The review copy's manifest: in the destination only, marked, never Stage 5's."""
    result = DeliveryManifest(
        workspace=str(workspace.root),
        destination=str(destination),
        edl_path=str(workspace.edl),
        edl_sha256_before=before,
        edl_sha256_after=after,
        items=items,
        review_copy=True,
        posting_notes=[
            "A review copy: watch it, then approve the edit (`workflow approve`) or ask for "
            "changes. Do not post it; the delivery after approval is named -FINAL.",
            *posting_notes(items, main, has_bed=edl.audio_bed is not None),
        ],
        **opening,
    )
    save_artifact(result, destination / "review-manifest.json")
    validate_delivery_manifest(result, require_ready=False)
    return result


def _rendered_without_music(workspace: Workspace, stem: str = "final") -> Path | None:
    """The approved final's own copy without its bed, if that render wrote one.

    Trusted only while it is the file the render recorded: a later render
    without a bed, or an edited copy, falls back to rendering it again.
    """
    from social_video.schemas.qa import RenderManifest

    path = workspace.renders / f"{stem}.manifest.json"
    if not path.is_file():
        return None
    try:
        approved = load_artifact(RenderManifest, path)
    except ValidationError:
        return None
    if not approved.no_music_output or not approved.no_music_sha256:
        return None
    quiet = Path(approved.no_music_output)
    if not quiet.is_file() or sha256_file(quiet) != approved.no_music_sha256:
        return None
    return quiet


def _approved_switches(workspace: Workspace, stem: str = "final") -> tuple[bool, bool]:
    """Whether the approved final had its voice cleaned and its picture corrected.

    Variants are rendered the same way: a final rendered with
    `--no-audio-cleanup` or `--no-picture-correction` was approved like that,
    and a variant that put the correction back would not be the video that
    was reviewed.
    """
    from social_video.schemas.qa import RenderManifest

    path = workspace.renders / f"{stem}.manifest.json"
    if not path.is_file():
        return True, True
    try:
        approved = load_artifact(RenderManifest, path)
    except ValidationError:
        return True, True
    return approved.audio_cleanup_policy != "none", approved.picture_policy != "none"


def posting_notes(items: list[DeliveryItem], main: Path, *, has_bed: bool) -> list[str]:
    """Which delivered video goes where, for the person posting it.

    A bed mixed into the file and a sound added in the app play together, so
    the two ways of having music need different files. The tool never sources
    or clears music; these notes say what the files are, not what is allowed.
    """
    videos = [Path(i.path) for i in items if i.kind == "video"]
    if main not in videos:
        return []
    quiet = next((v for v in videos if v.name.endswith("-no-music.mp4")), None)
    if quiet is not None:
        notes = [
            f"Instagram Reels: post {quiet.name} and add a sound in the app, turned down "
            "under the voice.",
            f"TikTok and YouTube Shorts: post {main.name}; its music is already mixed in.",
        ]
    elif has_bed:
        notes = [
            f"{main.name} has its music mixed in; do not add another sound over it in an app. "
            "A version without the bed was not asked for."
        ]
    else:
        notes = [
            f"{main.name} has no music: the edit has no audio_bed. On Instagram Reels add a "
            "sound in the app, turned down under the voice; for a version with music mixed "
            "in, give the edit a bed (a file you hold the rights to) and deliver again."
        ]
    notes.append(
        "An ad, a paid partnership or a business account: the popular music in the apps' "
        "libraries is not licensed for it. Use music you hold the rights to, or the "
        "platform's library for commercial use."
    )
    return notes


def _hook_check(workspace: Workspace, video: Path, items: list[DeliveryItem], captions) -> dict:
    """Advisory hook findings for the delivered video; never blocking."""
    from social_video.qa.hook import check_hook

    if not any(Path(i.path) == video for i in items):
        return {}
    from social_video.qa.hook import workspace_words

    report = check_hook(
        captions, video, analysis_dir=workspace.analysis, words=workspace_words(workspace)
    )
    return {"hook_check": report.score, "hook_check_fixes": report.fixes}


def _reel_check(
    workspace: Workspace,
    video: Path,
    items: list[DeliveryItem],
    edl,
    captions: CaptionTrack | None,
    plan: MotionPlan | None,
    specs: list[PlatformSpec],
) -> dict:
    """Advisory short-form findings for the delivered video; never blocking."""
    from social_video.qa.reel import check_reel

    if not any(Path(i.path) == video for i in items):
        return {}
    result = check_reel(
        video, edl, captions=captions, plan=plan, platforms=specs,
        publish=(
            load_artifact(PublishMetadata, workspace.publish_metadata)
            if workspace.publish_metadata.is_file()
            else None
        ),
        analysis_dir=workspace.analysis,
    )  # fmt: skip
    return {"reel_check": f"{result.passed}/{result.total}", "reel_check_warnings": result.warnings}


def _opening(
    workspace: Workspace,
    main: Path,
    clean: Path,
    items: list[DeliveryItem],
    edl,
    sources,
    captions: CaptionTrack | None,
    plan: MotionPlan | None,
    contract: BrandContract | None,
    first_frame_note: str,
) -> dict:
    """Opening QA of the delivered video, as manifest fields; empty without one."""
    from social_video.motion.film import load_registry
    from social_video.qa.opening import check_opening, manifest_fields
    from social_video.schemas.brief import Brief
    from social_video.schemas.config import OpeningPolicy

    videos = [Path(i.path) for i in items if i.kind == "video"]
    video = main if main in videos else (videos[0] if videos else None)
    if video is None:
        return {}
    # Without a compiled project contract the facts are recorded, not enforced.
    policy = contract.opening if contract else OpeningPolicy(opening_policy="free")
    brief = load_artifact(Brief, workspace.brief) if workspace.brief.is_file() else None
    report = check_opening(
        video,
        edl,
        plan,
        captions if video != clean else None,
        policy,
        sources=sources,
        film_segments=load_registry(workspace).segments,
        brief_first_text=brief.first_cue_text if brief else "",
        first_frame_note=first_frame_note,
        analysis_dir=workspace.analysis,
    )
    return manifest_fields(report)


def validate_delivery_manifest(manifest: DeliveryManifest, *, require_ready: bool = True) -> None:
    if require_ready and manifest.opening_ready is False:
        raise ValidationError(
            "the delivery is not ready: " + "; ".join(manifest.opening_issues or ["opening QA"])
        )
    if manifest.edl_sha256_before != manifest.edl_sha256_after:
        raise ValidationError("delivery manifest records a changed EDL")
    if sha256_file(Path(manifest.edl_path)) != manifest.edl_sha256_after:
        raise ValidationError("current EDL hash no longer matches delivery manifest")
    for item in manifest.items:
        path = Path(item.path)
        if not path.is_file():
            raise ValidationError(f"delivered file is missing: {path}")
        if sha256_file(path) != item.sha256:
            stat = path.stat()
            changed = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(
                timespec="seconds"
            )
            raise ValidationError(
                f"delivered file hash mismatch: {path} is not the file delivered "
                f"({item.size_bytes} bytes then, {stat.st_size} now, last written {changed} "
                "UTC). Something rewrote it after delivery (another program, a sync or "
                "antivirus tool, a second delivery into the same folder); deliver again."
            )
        if item.qa_report:
            report_path = Path(item.qa_report)
            if not report_path.is_file():
                raise ValidationError(f"delivery QA report is missing: {report_path}")
            if item.qa_report_sha256 != sha256_file(report_path):
                raise ValidationError(f"delivery QA report hash mismatch: {report_path}")


def _captions(edl) -> tuple[CaptionTrack | None, Path | None]:
    if not edl.captions:
        return None, None
    path = Path(edl.captions)
    json_path = path if path.suffix.casefold() == ".json" else path.with_suffix(".json")
    return (load_artifact(CaptionTrack, json_path), path) if json_path.is_file() else (None, path)


def _check_publish_limits(metadata: PublishMetadata, specs: list[PlatformSpec]) -> None:
    """A title the platform truncates is a title nobody reads to the end."""
    from social_video.publish_template import placeholders

    left = [
        p
        for text in (metadata.title, metadata.description, metadata.cta or "", metadata.alt_text)
        for p in placeholders(text)
    ]
    if left:
        raise ValidationError(
            "publish.json still holds template placeholders: "
            + ", ".join(left[:3])
            + (" ..." if len(left) > 3 else "")
            + "; write them before delivering"
        )
    for spec in specs:
        if len(metadata.title) > spec.title_max_chars:
            raise ValidationError(
                f"title is {len(metadata.title)} characters; {spec.name} shows "
                f"{spec.title_max_chars}"
            )
        if len(metadata.description) > spec.description_max_chars:
            raise ValidationError(
                f"description is {len(metadata.description)} characters; {spec.name} allows "
                f"{spec.description_max_chars}"
            )
        if len(metadata.hashtags) > spec.hashtag_max:
            raise ValidationError(
                f"{len(metadata.hashtags)} hashtags exceed the {spec.name} limit of "
                f"{spec.hashtag_max}"
            )


def _video_item(
    path: Path,
    edl,
    captions: CaptionTrack | None,
    destination: Path,
    specs: list[PlatformSpec] | None = None,
    contract: BrandContract | None = None,
    limit_bytes: int | None = None,
) -> DeliveryItem:
    fit = fit_to_size(path, limit_bytes) if limit_bytes else None
    report = check_render(path, edl, captions=captions)
    info = probe(path) if specs else None
    for spec in specs or []:
        assert info is not None
        report.checks.extend(
            platform_checks(
                spec,
                duration=info.duration,
                width=info.video.width if info.video else None,
                height=info.video.height if info.video else None,
                contract=contract,
            )
        )
    report_path = destination / f"{path.stem}.qa.json"
    save_artifact(report, report_path)
    if not report.passed:
        raise ValidationError(f"delivery QA failed for {path}: {report.status}")
    return DeliveryItem(
        kind="video",
        path=str(path),
        size_bytes=path.stat().st_size,
        format="mp4",
        sha256=sha256_file(path),
        qa_status=str(report.status),
        qa_report=str(report_path),
        qa_report_sha256=sha256_file(report_path),
        size_limit_bytes=limit_bytes,
        video_bitrate_kbps=fit.video_kbps if fit else None,
        av_error_ms=(
            round(fit.av_error_s * 1000, 1) if fit and fit.av_error_s is not None else None
        ),
    )


def _file_item(kind: str, path: Path, format_name: str) -> DeliveryItem:
    return DeliveryItem(
        kind=kind,
        path=str(path),
        size_bytes=path.stat().st_size,
        format=format_name,
        sha256=sha256_file(path),
        qa_status="not_applicable",
    )


def _copy_atomic(source: Path, target: Path) -> None:
    # Read back: the hash recorded is the one the destination will give later.
    atomic_copy(source, target, verify=True)


def _parse_resolution(value: str) -> tuple[int, int]:
    try:
        width_text, height_text = value.lower().split("x", 1)
        width, height = int(width_text), int(height_text)
    except ValueError as exc:
        raise ValidationError(f"invalid delivery resolution {value!r}; use WIDTHxHEIGHT") from exc
    if width <= 0 or height <= 0 or width % 2 or height % 2:
        raise ValidationError("delivery resolution must contain positive even dimensions")
    return width, height
