"""Load, validate and compile project video configuration."""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
from pathlib import Path

import yaml

from social_video.config_migration import migrate_project_config
from social_video.errors import ValidationError
from social_video.fsutil import atomic_write_text
from social_video.paths import normalize_user_path
from social_video.schemas.base import save_artifact
from social_video.schemas.brand import BrandProfile, CaptionCase, CaptionPosition, CaptionStyle
from social_video.schemas.config import BrandContract, ProjectVideoConfig
from social_video.workspace.layout import Workspace

CONFIG_CANDIDATES = (Path(".social-video/config.yaml"), Path("social-video.yaml"))

DEFAULT_CONFIG = """schema_version: 1
brand_name: Project brand
font: Lato
font_file:
font_fallback:
  - Noto Sans
  - DejaVu Sans
brand_colors:
  - "#28BCA5"
logo_file:
logo_usage: none
caption_style:
  case: as_spoken
  font_weight: bold
  text_color: "#FFFFFF"
  background_color: "#28BCA5"
  background_style: rounded_box
  corner_radius: 24
  outline_color: "#394463"
  # `none` on top of a background box: an outline thickens every glyph and
  # costs the line width that long words need.
  outline_or_shadow: none
  # Percent of output height. 3.6% is ~69 px at 1080x1920, which fits an
  # ordinary Polish phrase in two lines. Larger values do not, and captions
  # are never truncated to make them fit.
  font_size_pct: 3.6
  max_lines: 2
  max_words_per_cue: 4
  max_chars_per_cue: 24
  position: lower_safe_zone
  bottom_margin_pct: 22
  # Colour the word being spoken while it is spoken.
  active_word_highlight: false
  highlight_color: "#FFD400"
  # How the spoken word moves: none, pop or box. Empty follows motion_energy.
  animation: ""
  # With label_style: scene_frame, how opaque the frame's fill is (0-100).
  # 0 keeps the outline and the title and leaves the picture clear behind it.
  scene_frame_fill_pct: 30
  # Brand words drawn in their own colour wherever they are spoken. One word
  # per entry; list inflected forms separately.
  emphasis_words: []
  emphasis_color: "#FFD400"
  # Keep a caption up through a pause within one shot, so a scene frame is
  # never empty.
  hold_through_pauses: false
safe_margins:
  top: 6
  right: 6
  bottom: 22
  left: 6
editing_profile: calm-expert
punch_in_intensity: 0.25
# How much the cut moves: calm (restrained), lively (Reels/Shorts rhythm) or bold.
motion_energy: lively
# Visual family of the motion layer: editorial, bold-social or tech-minimal.
style_pack: editorial
# How a scene label is drawn: chip (a pill in the top zone) or scene_frame (the
# title of a frame around that scene's captions; never mistaken for a caption).
label_style: chip
# The brand's second colour, for the scene-frame tab, list card and CTA text.
# Empty means the second entry of brand_colors.
secondary_color:
broll_density: 0
music_policy: none
sfx_policy: none
# Voice cleanup. `measured` repairs only what this recording measures as
# broken -- rumble, mains hum, an audible noise floor, hot sibilants, a wide
# loudness range -- each with a ceiling that keeps it the same voice. Every
# render reports what it changed. Set `none` to render the audio as recorded,
# or pass `--no-audio-cleanup` to one render.
audio_cleanup_policy: measured
# Picture correction, on the same terms. `measured` lifts a recording that
# measures dark (toward the better-lit recordings of the same edit), restores
# contrast, sharpens one the edit enlarges and lightly denoises a heavily
# compressed one -- each with a ceiling, none on a good recording. Set `none`
# to render the picture as recorded, or pass `--no-picture-correction`.
picture_policy: measured
# Whether this project permits sending a prompt to an image tool. That covers
# the agent's own native ImageGen as well as an API: the prompt leaves the
# machine either way. `ask` (default): the user says yes to each image; `optional`:
# the project consents; `none` blocks every route. Media is never uploaded.
image_generation_policy: ask
# Whether the logo and brand font file may be uploaded to a Claude Motion film.
# `none` keeps them on this machine. The recording itself is never uploaded.
brand_asset_upload: none
# The opening. content_first: the first frame is the scene, never a title card,
# cover or logo; no silence beyond max_leading_silence_s; an end card only at
# the end. The first caption starts at 0.0 s with the whole first sentence.
opening_policy: content_first
cover_in_timeline: false
first_cue_full_sentence: true
first_cue_max_words: 8
max_leading_silence_s: 0.3
target_platforms: []
default_aspect_ratio: "9:16"
default_resolution: "1080x1920"
default_fps_policy: "30"
delivery_output:
"""


def find_project_config(project_root: Path) -> Path | None:
    root = project_root.resolve()
    return next(
        (root / relative for relative in CONFIG_CANDIDATES if (root / relative).is_file()),
        None,
    )


#: The choices that change how every edit looks and moves. A project that
#: leaves them out gets the schema defaults -- calm, no karaoke, no animation --
#: which nobody chose; `config init` asks for them and writes them down, and
#: `config validate` names any still left to the default.
STYLE_DECISIONS: dict[str, str] = {
    "motion_energy": "How much the cut moves: calm, lively or bold",
    "style_pack": "Visual family of the motion layer: editorial, bold-social or tech-minimal",
    "label_style": "Scene labels as a chip, or as the title of a frame (scene_frame)",
    "caption_style.active_word_highlight": "Colour the word being spoken (karaoke): true/false",
    "caption_style.animation": "How the spoken word moves: none, pop, box, or empty for energy",
    "caption_style.emphasis_words": "Brand words drawn in their own colour",
}


def init_project_config(
    project_root: Path, *, force: bool = False, choices: dict[str, object] | None = None
) -> Path:
    """Write the documented template, with the style decisions filled in.

    ``choices`` maps keys of `STYLE_DECISIONS` to values; the rest keep the
    template's explicit values, so every decision is in the file either way.
    """
    target = project_root.resolve() / ".social-video" / "config.yaml"
    if target.exists() and not force:
        raise ValidationError(f"project config already exists: {target}; use --force to replace it")
    text = DEFAULT_CONFIG
    for key, value in (choices or {}).items():
        if key not in STYLE_DECISIONS:
            raise ValidationError(f"not a style decision: {key}")
        name = key.rsplit(".", 1)[-1]
        rendered = yaml.safe_dump(value, default_flow_style=True, allow_unicode=True).strip()
        rendered = rendered.removesuffix("\n...").strip()
        indent = "  " if "." in key else ""
        line = re.compile(rf"(?m)^{indent}{re.escape(name)}:.*$")
        if not line.search(text):
            raise ValidationError(f"the template has no {key}")
        entry = f"{indent}{name}: {rendered}"
        text = line.sub(entry.replace("\\", "\\\\"), text, count=1)
    try:
        ProjectVideoConfig.model_validate(yaml.safe_load(text) or {})
    except ValueError as exc:
        raise ValidationError(f"these choices do not make a valid config: {exc}") from exc
    # The file the user edits by hand: never leave it truncated.
    atomic_write_text(target, text)
    return target


def implicit_defaults(path: Path) -> dict[str, object]:
    """The style decisions this config leaves to the schema default, with that default."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    config = load_project_config(path)
    missing: dict[str, object] = {}
    for key in STYLE_DECISIONS:
        head, _, tail = key.partition(".")
        present = (tail in (raw.get(head) or {})) if tail else head in raw
        if not present:
            missing[key] = getattr(config.caption_style, tail) if tail else getattr(config, head)
    return missing


def font_install_hint(family: str) -> str:
    """How to get a font family onto this machine, or point the config at a file."""
    package = "fonts-" + re.sub(r"[^a-z0-9]+", "-", family.casefold()).strip("-")
    return (
        f"install {family!r} inside WSL/Linux (Debian/Ubuntu: `sudo apt install {package}`; "
        f"or copy its .ttf files to ~/.local/share/fonts and run `fc-cache -f`), "
        f"or set font_file to a .ttf/.otf in the project"
    )


def load_project_config(path: Path) -> ProjectVideoConfig:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise ValidationError(f"cannot read project video config {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValidationError(f"project video config must be a mapping: {path}")
    # Renames carry over silently; a stale editorial value raises instead.
    migrated = migrate_project_config(raw, source=str(path))
    try:
        config = ProjectVideoConfig.model_validate(migrated)
    except Exception as exc:
        raise ValidationError(f"invalid project video config {path}: {exc}") from exc
    _validate_local_assets(config, path.parent)
    return config


def compile_brand_contract(
    config_path: Path, workspace: Workspace | None, *, project_root: Path | None = None
) -> BrandContract:
    """Compile the config into a contract; save it into ``workspace`` when given.

    Without a workspace nothing is written: validating a project must not
    create an edit folder in it.
    """
    config_path = config_path.resolve()
    config = load_project_config(config_path)
    root = (project_root or _config_project_root(config_path)).resolve()
    font_file = (
        _resolve_asset(config.font_file, root) if config.font_file else _system_font(config.font)
    )
    if font_file is None:
        raise ValidationError(
            f"configured font family {config.font!r} is not installed and font_file was not set; "
            + font_install_hint(config.font)
        )
    title_font_file = _title_font(config, root, font_file)
    logo_file = _resolve_asset(config.logo_file, root) if config.logo_file else None
    if config.logo_usage == "required" and logo_file is None:
        raise ValidationError("branding requires a logo, but logo_file was not configured")
    style = config.caption_style
    from social_video.motion.energy import energy_preset

    energy = energy_preset(config.motion_energy)
    brand = BrandProfile(
        name=config.brand_name,
        captions=CaptionStyle(
            font_family=config.font,
            font_file=str(font_file) if font_file else None,
            font_size_pct=style.font_size_pct,
            bold=style.font_weight == "bold",
            primary_colour=style.text_color,
            background_colour=style.background_color,
            background_box=style.background_style.value != "none",
            background_style=style.background_style,
            corner_radius=style.corner_radius,
            outline_colour=style.outline_color,
            outline_or_shadow=style.outline_or_shadow,
            outline_width=_outline_px(style, config.resolution[1]),
            outline_width_pct=(
                style.outline_width_pct if style.outline_or_shadow.value == "outline" else None
            ),
            mode=style.mode,
            step_numbers=style.step_numbers,
            shadow=3 if style.outline_or_shadow.value == "shadow" else 0,
            position=CaptionPosition(style.position),
            margin_pct=style.bottom_margin_pct,
            case=CaptionCase(style.case),
            max_lines=style.max_lines,
            max_words_per_cue=style.max_words_per_cue,
            max_chars_per_cue=style.max_chars_per_cue,
            highlight_active_word=style.active_word_highlight,
            highlight_colour=style.highlight_color,
            emphasis_words=list(style.emphasis_words),
            emphasis_colour=style.emphasis_color,
            emphasis_mark=style.emphasis_mark,
            animation=style.animation or energy.caption_animation,
            upcoming_word_opacity=style.upcoming_word_opacity,
            scene_frame_fill_pct=style.scene_frame_fill_pct,
            first_cue_full_sentence=config.first_cue_full_sentence,
            first_cue_max_words=config.first_cue_max_words,
            hold_through_pauses=config.hold_through_pauses,
        ),
        title_font_family=config.title_font or config.font,
        accent_colour=(config.brand_colors or [style.background_color])[0],
        brand_colours=list(config.brand_colors),
        secondary_colour=config.secondary_colour,
        label_style=config.label_style,
        logo_path=str(logo_file) if logo_file else None,
        logo_usage=config.logo_usage,
        safe_margin_pct=max(config.safe_margins.values(), default=6),
        # calm keeps the configured intensity exactly; a livelier energy raises
        # it, but a project that set 0 (no movement) stays still.
        motion_intensity=(
            config.punch_in_intensity
            if energy.name == "calm" or config.punch_in_intensity == 0
            else max(config.punch_in_intensity, energy.motion_intensity)
        ),
        punch_in_max=energy.punch_in_max,
        motion_energy=energy.name,
        style_pack=config.style_pack,
        broll_density=config.broll_density,
        broll_library=(
            str(_resolve_output(config.broll_library, root)) if config.broll_library else None
        ),
        broll_synonyms={k.casefold(): list(v) for k, v in config.broll_synonyms.items()},
        sticker_allowlist=list(config.sticker_allowlist),
        icon_dictionary=(
            str(_resolve_asset(config.icon_dictionary, root)) if config.icon_dictionary else None
        ),
        music_enabled=config.music_policy != "none",
        sfx_enabled=config.sfx_policy != "none",
    )
    width, height = config.resolution
    contract = BrandContract(
        project_config_path=str(config_path),
        project_config_sha256=hashlib.sha256(config_path.read_bytes()).hexdigest(),
        project_root=str(root),
        brand=brand,
        output_width=width,
        output_height=height,
        output_fps=config.fps,
        delivery_output=(
            str(_resolve_output(config.delivery_output, root)) if config.delivery_output else None
        ),
        resolved_font_file=str(font_file) if font_file else None,
        resolved_title_font_file=str(title_font_file) if title_font_file else None,
        resolved_logo_file=str(logo_file) if logo_file else None,
        image_generation_enabled=config.image_generation_policy in ("optional", "required"),
        image_generation_policy=config.image_generation_policy,
        brand_asset_upload=config.brand_asset_upload,
        opening=config.opening,
        music_policy=config.music_policy,
        music_bed=config.music_bed,
        sfx_policy=config.sfx_policy,
        audio_cleanup_policy=config.audio_cleanup_policy,
        speech_level_max_gain_db=config.speech_level_max_gain_db,
        picture_policy=config.picture_policy,
        end_style=config.end_style,
        punch_in_words=list(config.punch_in_words),
        motion_effects=config.motion_effects,
        author_signature=config.author_signature,
        share_cta=config.share_cta,
        story_caption=config.story_caption,
        prop_library=str(_prop_library(config, root)),
        target_platforms=list(config.target_platforms),
        safe_margins={
            "top": config.safe_margins.get("top", 6),
            "right": config.safe_margins.get("right", 6),
            "bottom": config.safe_margins.get("bottom", style.bottom_margin_pct),
            "left": config.safe_margins.get("left", 6),
        },
    )
    contract.validate_assets()
    if workspace is not None:
        workspace.ensure()
        save_artifact(contract, workspace.brand_contract)
    return contract


def _outline_px(style, height: int) -> float:
    """The caption outline in pixels of this output: 3 px, or its share of the font."""
    if style.outline_or_shadow.value != "outline":
        return 0
    if style.outline_width_pct is None:
        return 3
    font_px = style.font_size_pct / 100 * height
    return round(font_px * style.outline_width_pct / 100, 1)


def _prop_library(config, root: Path) -> Path:
    from social_video.motion.props import library_dir

    return library_dir(root, config.prop_library)


def _title_font(config, root: Path, caption_font: Path | None) -> Path | None:
    """The title font file, or ``None`` when titles use the captions' font."""
    if config.title_font_file:
        return _resolve_asset(config.title_font_file, root)
    if not config.title_font or config.title_font == config.font:
        return None
    found = _system_font(config.title_font)
    if found is None:
        raise ValidationError(
            f"configured title_font {config.title_font!r} is not installed and "
            "title_font_file was not set; " + font_install_hint(config.title_font)
        )
    return found


def apply_contract_to_edl(edl, contract: BrandContract):
    edl.output_width = contract.output_width
    edl.output_height = contract.output_height
    edl.output_fps = contract.output_fps
    edl.brand_profile = contract.project_config_sha256
    return edl


def _config_project_root(path: Path) -> Path:
    return path.parent.parent if path.parent.name == ".social-video" else path.parent


def _resolve_asset(value: str, root: Path, *, must_exist: bool = True) -> Path:
    path = Path(value).expanduser()
    resolved = (root / path).resolve() if not path.is_absolute() else path.resolve()
    try:
        resolved.relative_to(root)
    except ValueError:
        raise ValidationError(f"configured project path escapes project root: {value}") from None
    if must_exist and not resolved.is_file():
        raise ValidationError(f"configured project asset does not exist: {resolved}")
    return resolved


#: Configured files the contract is compiled from: a missing one stops it.
REQUIRED_FILES = ("font_file", "title_font_file", "logo_file", "icon_dictionary")
#: Configured files and folders read when there, recorded as unknown when not.
OPTIONAL_PATHS = (
    "brandbook", "editing_guide", "intro", "outro", "broll_library", "prop_library",
)  # fmt: skip


def missing_configured_paths(config: ProjectVideoConfig, root: Path) -> tuple[list[str], list[str]]:
    """Every configured path that is not there: (required, optional), as ``key: path``.

    Checked all at once, so a fresh project hears about every missing file in
    one message instead of one per attempt.
    """

    def missing(keys: tuple[str, ...]) -> list[str]:
        found = []
        for key in keys:
            value = getattr(config, key, None)
            if not value:
                continue
            path = Path(str(value)).expanduser()
            resolved = path if path.is_absolute() else root / path
            if not resolved.exists():
                found.append(f"{key}: {value}")
        return found

    return missing(REQUIRED_FILES), missing(OPTIONAL_PATHS)


def missing_optional_paths(config_path: Path, root: Path | None = None) -> list[str]:
    """The configured paths that are not there but are not needed to compile, as ``key: path``."""
    config = load_project_config(config_path)
    root = (root or _config_project_root(config_path.resolve())).resolve()
    return missing_configured_paths(config, root)[1]


def _validate_local_assets(config: ProjectVideoConfig, config_dir: Path) -> None:
    root = config_dir.parent if config_dir.name == ".social-video" else config_dir
    required, optional = missing_configured_paths(config, root)
    if required:
        also = (
            "\nAlso configured and missing, not required:\n  - " + "\n  - ".join(optional)
            if optional
            else ""
        )
        raise ValidationError(
            (
                f"{len(required)} configured project files do not exist"
                if len(required) > 1
                else "a configured project file does not exist"
            )
            + f" in {root}:\n  - "
            + "\n  - ".join(required)
            + also
            + "\nAdd them, or take their keys out of the config."
        )
    if config.font_file:
        font = _resolve_asset(config.font_file, root)
        if font.suffix.casefold() not in {".ttf", ".otf", ".woff", ".woff2"}:
            raise ValidationError(f"font_file must be a supported font file: {font}")
    if config.title_font_file:
        title = _resolve_asset(config.title_font_file, root)
        if title.suffix.casefold() not in {".ttf", ".otf", ".woff", ".woff2"}:
            raise ValidationError(f"title_font_file must be a supported font file: {title}")
    if config.logo_file:
        logo = _resolve_asset(config.logo_file, root)
        if logo.suffix.casefold() not in {".svg", ".png", ".webp", ".jpg", ".jpeg"}:
            raise ValidationError(f"logo_file must be SVG, PNG, WebP or JPEG: {logo}")


def _system_font(family: str) -> Path | None:
    fc_match = shutil.which("fc-match")
    if not fc_match:
        return None
    proc = subprocess.run(
        [fc_match, "-f", "%{family}\n%{file}", family],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    lines = proc.stdout.strip().splitlines()
    if proc.returncode != 0 or len(lines) < 2 or family.casefold() not in lines[0].casefold():
        return None
    candidate = Path(lines[1])
    return candidate.resolve() if candidate and candidate.is_file() else None


def _resolve_output(value: str, root: Path) -> Path:
    if len(value) >= 3 and value[1:3] in {":\\", ":/"}:
        return normalize_user_path(value)
    path = Path(value).expanduser()
    return (root / path).resolve() if not path.is_absolute() else path.resolve()
