"""Create, validate, advance, and resume workflow state without chat history."""

from __future__ import annotations

import json
import re
from importlib.resources import files
from pathlib import Path
from typing import Any

import yaml

from social_video.compatibility import validate_component_versions, validate_saved_versions
from social_video.errors import ValidationError
from social_video.fsutil import utc_timestamp
from social_video.paths import normalize_user_path
from social_video.project_config import compile_brand_contract, find_project_config
from social_video.project_context import discover_project_context, resolve_project_root
from social_video.remotion_license import resolve_attestation
from social_video.schemas.base import load_artifact, save_artifact
from social_video.schemas.delivery import DeliveryManifest
from social_video.schemas.editorial_qa import EditorialQA, EditorialQAStatus
from social_video.schemas.edl import EDL
from social_video.schemas.motion import MotionPlan
from social_video.schemas.plan import EditPlan
from social_video.schemas.qa import QAReport
from social_video.schemas.workflow import (
    ModelBudget,
    RemotionLicenseAttestation,
    RemotionLicenseSource,
    Renderer,
    WorkflowMode,
    WorkflowStage,
    WorkflowState,
)
from social_video.workspace.layout import Workspace

STAGE_ORDER = (
    WorkflowStage.EDITORIAL_PLAN,
    WorkflowStage.EXECUTION,
    WorkflowStage.EDITORIAL_REVIEW,
    WorkflowStage.FINALIZATION,
    WorkflowStage.DELIVERY,
)


def create_workflow(
    source_media: list[str | Path],
    workspace: Workspace,
    *,
    project_root: str | Path | None = None,
    model_budget: ModelBudget = ModelBudget.BALANCED,
    workflow_mode: WorkflowMode = WorkflowMode.GUIDED,
    renderer: Renderer = Renderer.REMOTION,
    remotion_license_attestation: RemotionLicenseAttestation | None = None,
    refresh_context: bool = False,
) -> WorkflowState:
    versions = validate_component_versions()
    # The gate runs before discovery, ingest or probing, so only the project
    # root is resolved first -- that reads nothing from the project.
    target = resolve_project_root(project_root)
    license_source: RemotionLicenseSource | None = (
        RemotionLicenseSource.CLI_FLAG if remotion_license_attestation is not None else None
    )
    if renderer is Renderer.REMOTION:
        remotion_license_attestation, license_source = resolve_attestation(
            target, explicit=remotion_license_attestation
        )
    workspace.ensure()
    context, _ = discover_project_context(target, workspace, refresh=refresh_context)
    config_path = find_project_config(target)
    executable_config = config_path is not None and _is_executable_config(config_path)
    if executable_config and config_path is not None:
        compile_brand_contract(config_path, workspace, project_root=target)
    configured_budget = context.config.get("model_budget")
    configured_mode = context.config.get("workflow_mode")
    if configured_budget and model_budget is ModelBudget.BALANCED:
        model_budget = ModelBudget(str(configured_budget))
    if configured_mode and workflow_mode is WorkflowMode.GUIDED:
        workflow_mode = WorkflowMode(str(configured_mode))
    now = utc_timestamp()
    state = WorkflowState(
        component_versions=versions,
        target_project_root=str(target),
        workspace=str(workspace.root),
        source_media=[str(normalize_user_path(item, must_exist=True)) for item in source_media],
        model_budget=model_budget,
        workflow_mode=workflow_mode,
        renderer=renderer,
        remotion_license_attestation=remotion_license_attestation,
        remotion_license_checked_at=now if remotion_license_attestation else None,
        remotion_license_source=license_source if remotion_license_attestation else None,
        project_context_path=str(workspace.project_context),
        edit_plan_path=str(workspace.edit_plan),
        motion_plan_path=str(workspace.motion_plan),
        edl_path=str(workspace.edl),
        preview_path=str(workspace.previews / "preview.mp4"),
        technical_qa_path=str(workspace.technical_qa),
        brand_contract_path=str(workspace.brand_contract) if executable_config else "",
        brand_qa_path=str(workspace.brand_qa) if executable_config else "",
        editorial_qa_path=str(workspace.editorial_qa),
        final_output_path=str(workspace.final / "final.mp4"),
        delivery_manifest_path=str(workspace.delivery_manifest),
        created_at=now,
        updated_at=now,
        **_recommendation(WorkflowStage.EDITORIAL_PLAN, model_budget, workflow_mode),
    )
    save_artifact(state, workspace.workflow_state)
    _record_runtime(workspace, target, state, context.config)
    return state


def _record_runtime(
    workspace: Workspace,
    project_root: Path,
    state: WorkflowState,
    config: dict[str, Any],
) -> None:
    """Write Stage 0's picture of the two machines, for resume and diagnosis.

    Session-dependent capabilities -- the agent's own image tool, a Canva MCP
    connection -- are written as `unknown_to_cli` in their own block. Only the
    agent can observe them, and they belong to the session rather than to the
    project, so they are never recorded here as a durable fact.
    """
    import shutil

    from social_video.paths import app_home, is_wsl_mount_path
    from social_video.runtime import detect_runtime
    from social_video.schemas.runtime import RuntimeRecord, ToolAvailability

    runtime = detect_runtime(
        configured_mode=str(config.get("runtime_mode") or "auto"),
        configured_distribution=(
            str(config["wsl_distribution"]) if config.get("wsl_distribution") else None
        ),
    )
    tools = ToolAvailability(
        cli=True,  # this code is the CLI
        ffmpeg=shutil.which("ffmpeg") is not None,
        ffprobe=shutil.which("ffprobe") is not None,
        python=True,
        node=shutil.which("node") is not None,
        remotion=_remotion_installed(),
        local_transcription=_transcription_available(),
    )
    record = RuntimeRecord(
        runtime_mode=runtime.mode.value,
        agent_platform=runtime.agent_platform,
        engine_platform=str(runtime.to_dict()["engine_platform"]),
        wsl_distribution=runtime.distribution.name if runtime.distribution else None,
        wsl_version=runtime.distribution.version if runtime.distribution else None,
        engine_version=runtime.engine_version,
        windows_project_path=str(project_root) if is_wsl_mount_path(project_root) else None,
        project_path=str(project_root),
        cache_root=str(app_home()),
        tools=tools,
        image_generation_policy=str(config.get("image_generation_policy") or "none"),
        remotion_license_attestation=(
            state.remotion_license_attestation.value
            if state.remotion_license_attestation is not None
            else None
        ),
        recorded_at=utc_timestamp(),
        problems=[item.value for item in runtime.problems],
    )
    save_artifact(record, workspace.runtime_record)


def _transcription_available() -> bool:
    try:
        import faster_whisper  # noqa: F401
    except ImportError:
        return False
    return True


def load_workflow(workspace: Workspace) -> WorkflowState:
    state = load_artifact(WorkflowState, workspace.workflow_state)
    if state.component_versions:
        validate_saved_versions(state.component_versions)
    return state


def advance_workflow(workspace: Workspace, completed: WorkflowStage) -> WorkflowState:
    state = load_workflow(workspace)
    if completed is WorkflowStage.COMPLETE:
        raise ValidationError("complete is not an executable workflow stage")
    if state.current_stage is not completed:
        raise ValidationError(
            f"cannot complete {completed.value}; current stage is {state.current_stage.value}"
        )
    _validate_stage_artifacts(state, completed)
    if completed not in state.completed_stages:
        state.completed_stages.append(completed)
    index = STAGE_ORDER.index(completed)
    next_stage = STAGE_ORDER[index + 1] if index + 1 < len(STAGE_ORDER) else WorkflowStage.COMPLETE
    state.current_stage = next_stage
    state.updated_at = utc_timestamp()
    for key, value in _recommendation(next_stage, state.model_budget, state.workflow_mode).items():
        setattr(state, key, value)
    save_artifact(state, workspace.workflow_state)
    return state


def set_renderer(
    workspace: Workspace,
    renderer: Renderer,
    *,
    remotion_license_attestation: RemotionLicenseAttestation | None = None,
) -> WorkflowState:
    """Switch an existing workflow's renderer, legacy FFmpeg workspaces included.

    Moving to Remotion passes the same licence gate as Stage 0. A preview made
    by the other renderer no longer describes what will ship, so a workflow
    past Stage 2 returns to it; the plan and every earlier artifact are kept.
    """
    state = load_workflow(workspace)
    if state.renderer is renderer:
        return state
    if renderer is Renderer.REMOTION:
        attestation, source = resolve_attestation(
            Path(state.target_project_root), explicit=remotion_license_attestation
        )
        state.remotion_license_attestation = attestation
        state.remotion_license_source = source
        state.remotion_license_checked_at = utc_timestamp()
    state.renderer = renderer
    if WorkflowStage.EXECUTION in state.completed_stages:
        cut = STAGE_ORDER.index(WorkflowStage.EXECUTION)
        state.completed_stages = [s for s in state.completed_stages if STAGE_ORDER.index(s) < cut]
        state.current_stage = WorkflowStage.EXECUTION
        for key, value in _recommendation(
            WorkflowStage.EXECUTION, state.model_budget, state.workflow_mode
        ).items():
            setattr(state, key, value)
    state.updated_at = utc_timestamp()
    save_artifact(state, workspace.workflow_state)
    return state


def approve_edit(
    workspace: Workspace, *, by: str, note: str = "", video: Path | None = None
) -> EditorialQA:
    """Record a person's approval of the edit as Stage 3's editorial QA.

    The approval names who gave it, when, and the video they watched (the
    latest render unless one is named). It does not complete Stage 3:
    `workflow complete 3` still validates the stage, so an approval can be
    recorded and read before anything moves on.
    """
    from social_video.fsutil import sha256_file, utc_timestamp
    from social_video.schemas.base import save_artifact

    person = " ".join(by.split())
    if not person:
        raise ValidationError("--by names the person who approved the edit")
    if workspace.workflow_state.is_file():
        state = load_workflow(workspace)
        if state.current_stage is not WorkflowStage.EDITORIAL_REVIEW:
            raise ValidationError(
                f"the workflow is at {state.current_stage.value}, not editorial_review; an "
                "approval belongs to Stage 3"
            )
    watched = video or latest_render(workspace)
    if watched is None or not watched.is_file():
        raise ValidationError(
            f"no rendered video in {workspace.root} to approve; render a preview first"
        )
    if workspace.editorial_qa.is_file():
        earlier = load_artifact(EditorialQA, workspace.editorial_qa)
        requested = earlier.status is EditorialQAStatus.CHANGES_REQUESTED
        if requested and watched.stat().st_mtime <= workspace.editorial_qa.stat().st_mtime:
            raise ValidationError(
                f"{workspace.editorial_qa} requests changes and {watched.name} was rendered "
                "before them; apply them (`apply-editorial-qa`), render and review again"
            )
    review = EditorialQA(
        status=EditorialQAStatus.APPROVED,
        approved_by=person,
        approved_at=utc_timestamp(),
        note=note.strip(),
        reviewed_video=str(watched.resolve()),
        reviewed_video_sha256=sha256_file(watched),
    )
    save_artifact(review, workspace.editorial_qa)
    return review


def latest_render(workspace: Workspace) -> Path | None:
    """The most recent final or preview render in the workspace, not a no-music copy."""
    candidates = [
        video
        for folder in (workspace.final, workspace.previews)
        if folder.is_dir()
        for video in folder.glob("*.mp4")
        if not video.stem.endswith("-no-music")
    ]
    return max(candidates, key=lambda video: video.stat().st_mtime, default=None)


def review_frames(workspace: Workspace) -> Path:
    """The frames to measure faces on: the latest render's base, or the render.

    The latest final or preview (`latest_render`); when a compositor drew
    over a base, that base, which has no graphics over the faces. With no
    render yet, the preview's path, for the caller to say it is missing.
    """
    from social_video.schemas.qa import RenderManifest

    render = latest_render(workspace)
    if render is None:
        return workspace.previews / "preview.mp4"
    manifest = workspace.renders / f"{render.stem}.manifest.json"
    if manifest.is_file():
        try:
            base = load_artifact(RenderManifest, manifest).base_render
        except ValidationError:
            base = None
        if base and Path(base).is_file():
            return Path(base)
    return render


def workflow_status(state: WorkflowState, *, language: str = "en") -> dict[str, Any]:
    missing = _missing_for_stage(state, state.current_stage)
    prompt = _next_prompt(state.current_stage, language)
    language_key = "pl" if language.casefold().startswith("pl") else "en"
    reasons = _routing()["reasons"][language_key]
    current_recommendation = _recommendation(
        state.current_stage, state.model_budget, state.workflow_mode
    )
    # Version 1 states have no provider map. Derive it from the central routing
    # table so existing workspaces immediately gain the new recommendations.
    next_models = state.recommended_next_models or current_recommendation["recommended_next_models"]
    reason = (
        "Etapowy workflow jest zakończony."
        if state.current_stage is WorkflowStage.COMPLETE and language_key == "pl"
        else "The staged workflow is complete."
        if state.current_stage is WorkflowStage.COMPLETE
        else reasons[state.current_stage.value]
    )
    return {
        "language": language_key,
        "current_stage": state.current_stage.value,
        "completed_stages": [stage.value for stage in state.completed_stages],
        "next_model_tier": state.recommended_next_model_tier,
        "next_model": state.recommended_next_model_name,
        "next_models": next_models,
        "reasoning_effort": state.recommended_reasoning_effort,
        "reason": reason,
        "handoff_required": state.handoff_required,
        "next_prompt": prompt,
        "required_artifacts": _required_paths(state, state.current_stage),
        "missing_artifacts": missing,
        "next_commands": _next_commands(state, missing),
        "workspace": state.workspace,
        "target_project_root": state.target_project_root,
        "renderer": state.renderer.value,
        "pending_motion_films": _pending_films(state),
        "remotion_license_attestation": (
            state.remotion_license_attestation.value
            if state.remotion_license_attestation is not None
            else None
        ),
        "remotion_license_source": (
            state.remotion_license_source.value
            if state.remotion_license_source is not None
            else None
        ),
    }


def _pending_films(state: WorkflowState) -> list[str]:
    """Claude Motion scenes specified and not yet imported, as film/scene.

    Resume comes from files: a session that wrote a spec and stopped while the
    user exported the film learns here what it is waiting for.
    """
    from social_video.motion.film import load_registry

    try:
        registry = load_registry(Workspace.at(state.workspace))
    except Exception:  # an unreadable registry is reported by the commands that use it
        return []
    return [f"{film}/{scene}" for film, scene in registry.pending()]


def _routing() -> dict[str, Any]:
    resource = files("social_video.workflow").joinpath("model-routing.json")
    return json.loads(resource.read_text(encoding="utf-8"))


def _recommendation(
    stage: WorkflowStage, budget: ModelBudget, mode: WorkflowMode
) -> dict[str, Any]:
    if stage is WorkflowStage.COMPLETE:
        return {
            "recommended_next_model_tier": "none",
            "recommended_next_model_name": "none",
            "recommended_next_models": {},
            "recommended_reasoning_effort": "none",
            "recommendation_reason": "The staged workflow is complete.",
            "handoff_required": False,
        }
    routing = _routing()
    tier = routing["stages"][budget.value][stage.value]
    model = routing["tiers"][tier]
    models = model["models"]
    primary_model = models[routing["primary_provider"]]
    continuous = mode is WorkflowMode.CONTINUOUS
    return {
        "recommended_next_model_tier": tier,
        "recommended_next_model_name": "current model" if continuous else primary_model,
        "recommended_next_models": models,
        "recommended_reasoning_effort": model["reasoning_effort"],
        "recommendation_reason": routing["reasons"]["en"][stage.value],
        "handoff_required": not continuous,
    }


def _validate_stage_artifacts(state: WorkflowState, stage: WorkflowStage) -> None:
    paths = _required_paths(state, stage)
    missing = [path for path in paths if not Path(path).is_file()]
    if missing:
        raise ValidationError(
            f"cannot complete {stage.value}; missing required artifact(s): " + ", ".join(missing)
        )
    if stage is WorkflowStage.EDITORIAL_PLAN:
        load_artifact(EditPlan, state.edit_plan_path)
    elif stage is WorkflowStage.EXECUTION:
        load_artifact(EDL, state.edl_path)
        if state.renderer is Renderer.REMOTION:
            load_artifact(MotionPlan, state.motion_plan_path)
        report = load_artifact(QAReport, state.technical_qa_path)
        if not report.passed:
            raise ValidationError("cannot complete Stage 2; technical QA failed")
    elif stage is WorkflowStage.EDITORIAL_REVIEW:
        if state.renderer is Renderer.REMOTION:
            load_artifact(QAReport, Workspace.at(state.workspace).motion_qa)
        load_artifact(EditorialQA, state.editorial_qa_path)
    elif stage is WorkflowStage.FINALIZATION:
        report = load_artifact(QAReport, state.technical_qa_path)
        if not report.passed:
            raise ValidationError("cannot complete Stage 4; technical QA failed")
        if state.brand_contract_path:
            brand_report = load_artifact(QAReport, state.brand_qa_path)
            if not brand_report.passed:
                raise ValidationError("cannot complete Stage 4; brand QA failed")
    elif stage is WorkflowStage.DELIVERY:
        from social_video.delivery import validate_delivery_manifest

        raw = json.loads(Path(state.delivery_manifest_path).read_text(encoding="utf-8"))
        if "schema_version" not in raw:
            if not isinstance(raw, dict):
                raise ValidationError("legacy delivery manifest root must be an object")
        else:
            manifest = load_artifact(DeliveryManifest, state.delivery_manifest_path)
            if manifest.review_copy:
                raise ValidationError(
                    "cannot complete Stage 5 with a review copy; deliver the approved edit"
                )
            validate_delivery_manifest(manifest)


def _required_paths(state: WorkflowState, stage: WorkflowStage) -> list[str]:
    if stage is WorkflowStage.EDITORIAL_PLAN:
        return [state.project_context_path, state.edit_plan_path]
    if stage is WorkflowStage.EXECUTION:
        required = [state.edl_path, state.preview_path, state.technical_qa_path]
        if state.renderer is Renderer.REMOTION:
            required.insert(1, state.motion_plan_path)
        return required
    if stage is WorkflowStage.EDITORIAL_REVIEW:
        # The motion layer is reviewed against measurements, not by eye alone.
        if state.renderer is Renderer.REMOTION:
            return [str(Workspace.at(state.workspace).motion_qa), state.editorial_qa_path]
        return [state.editorial_qa_path]
    if stage is WorkflowStage.FINALIZATION:
        required = [state.final_output_path, state.technical_qa_path]
        if state.brand_contract_path:
            required.append(state.brand_qa_path)
        return required
    if stage is WorkflowStage.DELIVERY:
        return [state.delivery_manifest_path]
    return []


def _missing_for_stage(state: WorkflowState, stage: WorkflowStage) -> list[str]:
    return [path for path in _required_paths(state, stage) if not Path(path).is_file()]


def _arg(value: str) -> str:
    """A path as a shell argument: bare when safe, else in double quotes.

    Double quotes read the same in bash, PowerShell and cmd, so a Windows
    path keeps its backslashes and a folder name with spaces stays one word.
    """
    return value if re.fullmatch(r"[\w./\\:~+@=,-]+", value) else f'"{value}"'


def _next_commands(state: WorkflowState, missing: list[str]) -> list[dict[str, str]]:
    """The command that writes each missing artifact, so a resumed session need not guess.

    The editorial QA has none: the supervising editor writes it in Stage 3.
    """
    ws = _arg(state.workspace)
    source = _arg(state.source_media[0])
    makers = {
        state.project_context_path: (
            f"social-video-agent context refresh {_arg(state.target_project_root)} -w {ws}"
        ),
        state.edit_plan_path: f"social-video-agent plan {source} -w {ws}",
        state.edl_path: f"social-video-agent compile -w {ws}",
        state.motion_plan_path: (
            f"social-video-agent motion suggest {source} -w {ws}, "
            f"then social-video-agent motion accept IDS -w {ws}"
        ),
        state.preview_path: f"social-video-agent render {ws} --quality preview",
        state.technical_qa_path: f"social-video-agent qa {ws}",
        str(Workspace.at(state.workspace).motion_qa): f"social-video-agent motion qa -w {ws}",
        state.final_output_path: f"social-video-agent render {ws} --quality final",
        state.brand_qa_path: f"social-video-agent qa {ws}",
        state.delivery_manifest_path: f"social-video-agent deliver {ws}",
    }
    return [{"artifact": path, "command": makers[path]} for path in missing if path in makers]


def _next_prompt(stage: WorkflowStage, language: str) -> str:
    polish = language.casefold().startswith("pl")
    prompts = {
        WorkflowStage.EDITORIAL_PLAN: (
            "Kontynuuj social-video-agent z Etapem 1."
            if polish
            else "Continue social-video-agent with Stage 1."
        ),
        WorkflowStage.EXECUTION: (
            "Kontynuuj social-video-agent z Etapem 2."
            if polish
            else "Continue social-video-agent with Stage 2."
        ),
        WorkflowStage.EDITORIAL_REVIEW: (
            "Przejrzyj podgląd social-video w Etapie 3."
            if polish
            else "Review the social-video preview with Stage 3."
        ),
        WorkflowStage.FINALIZATION: (
            "Kontynuuj finalizację w Etapie 4."
            if polish
            else "Continue social-video-agent with Stage 4."
        ),
        WorkflowStage.DELIVERY: (
            "Utwórz warianty dostawy w Etapie 5."
            if polish
            else "Create delivery variants with Stage 5."
        ),
        WorkflowStage.COMPLETE: "",
    }
    return prompts[stage]


def _remotion_installed() -> bool:
    from social_video.remotion_runtime import locate_runtime

    runtime = locate_runtime()
    return runtime is not None and runtime.dependencies_installed


def _is_executable_config(path: Path) -> bool:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return True
    return isinstance(raw, dict) and (
        "schema_version" in raw
        or any(
            key in raw
            for key in (
                "font_file",
                "logo_file",
                "brand_colors",
                "caption_style",
                "delivery_output",
            )
        )
    )
