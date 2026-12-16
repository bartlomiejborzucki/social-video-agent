"""Versioned, executable project video configuration."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from social_video.schemas.base import Artifact
from social_video.schemas.brand import BrandProfile, CaptionBackgroundStyle, CaptionOutlineStyle

#: How cues are cut and lit; see `CaptionConfig.mode`.
CaptionMode = Literal["karaoke", "phrase"]


class CaptionConfig(BaseModel):
    """Caption presentation, in units that survive a change of resolution.

    The defaults are the reference values for a 9:16 short: a caption that is
    small enough for an ordinary Polish phrase to fit two lines at 1080x1920,
    cued short enough that the sentence breaks on words rather than on the
    frame edge, and clear of the platform UI at the bottom.
    """

    model_config = ConfigDict(extra="forbid")

    case: Literal["as_spoken", "upper", "lower"] = "as_spoken"
    font_weight: Literal["normal", "bold"] = "bold"
    text_color: str = "#FFFFFF"
    background_color: str = "#000000"
    background_style: CaptionBackgroundStyle = CaptionBackgroundStyle.NONE
    corner_radius: int = Field(default=24, ge=0, le=200)
    outline_color: str = "#000000"
    #: `none` by default: an outline on top of a background box thickens every
    #: glyph and costs the line width that long words need.
    outline_or_shadow: CaptionOutlineStyle = CaptionOutlineStyle.NONE
    #: Percentage of output height, so the size means the same at 720p and
    #: 1080p. 3.6% of a 1920-pixel frame is ~69 px, which fits roughly 13
    #: Polish characters per line inside a 9:16 safe area. The old renderer
    #: default of 5% is ~96 px, which does not, and used to be clamped away.
    font_size_pct: float = Field(default=3.6, ge=1.5, le=12.0)
    max_lines: int = Field(default=2, ge=1, le=4)
    max_words_per_cue: int = Field(default=4, ge=1, le=20)
    #: Hard limit on cue length. This is what splits a long sentence into
    #: several cues at word and clause boundaries, before any layout happens.
    max_chars_per_cue: int = Field(default=24, ge=8, le=60)
    position: Literal["bottom", "center", "top", "lower_third", "lower_safe_zone"] = (
        "lower_safe_zone"
    )
    bottom_margin_pct: float = Field(default=22, ge=0, le=45)
    #: Colour the word being spoken, exactly while it is spoken. Needs word
    #: timings in the caption track, which local transcription provides.
    active_word_highlight: bool = False
    highlight_color: str = "#FFD400"
    #: Brand words drawn in `emphasis_color` wherever they are spoken, matched
    #: case-insensitively and ignoring punctuation. Inflected forms are
    #: listed separately: `Studio` does not also match `Studia`.
    emphasis_words: list[str] = Field(default_factory=list, max_length=100)
    emphasis_color: str = "#FFD400"
    #: A hand-drawn mark on each emphasis word as it is spoken: a marker
    #: highlight, an underline or a circle. Drawn by Remotion only.
    emphasis_mark: Literal["none", "highlight", "underline", "circle"] = "none"
    #: How the spoken word moves. Empty means "what motion_energy implies".
    animation: Literal["", "none", "pop", "box"] = ""
    #: Opacity of the words of the caption on screen that are not spoken yet,
    #: so the eye reads ahead of the voice no further than the voice goes.
    #: 1.0 (the default) draws them like the rest. Drawn by Remotion only.
    upcoming_word_opacity: float = Field(default=1.0, ge=0.3, le=1.0)
    #: With `label_style: scene_frame`: how opaque the frame's fill is, 0-100.
    #: The default 30 tints the picture behind the captions in the secondary
    #: colour; 0 keeps the outline and the title and leaves the picture clear,
    #: so the caption's own box is the only background behind the words.
    scene_frame_fill_pct: int = Field(default=30, ge=0, le=100)
    #: Within one scene, keep a caption on screen until the next one starts,
    #: so a pause in the speech never leaves the scene frame empty. A cut to
    #: another range, or a pause of more than two seconds, still clears it.
    hold_through_pauses: bool = False
    #: `karaoke` (the default): cues follow the word and character limits and
    #: may light the spoken word. `phrase`: cues of 3-6 words that break where
    #: the sentence breaks (punctuation, a conjunction), never lit word by
    #: word, each on screen at most 2.5 s.
    mode: CaptionMode = "karaoke"
    #: Width of the caption outline, as a percentage of the font size. Empty
    #: keeps the renderer's default; used when `outline_or_shadow` is outline.
    outline_width_pct: float | None = Field(default=None, ge=1.0, le=25.0)
    #: Put "1." / "2." in front of a cue that starts a step ("po pierwsze",
    #: "krok 2"). The transcript is never changed, only the caption text.
    step_numbers: bool = False

    @model_validator(mode="after")
    def _phrase_is_not_lit(self) -> CaptionConfig:
        if self.mode == "phrase" and self.active_word_highlight:
            raise ValueError(
                "phrase captions are not lit word by word; set active_word_highlight: false "
                "or mode: karaoke"
            )
        if self.mode == "phrase" and self.upcoming_word_opacity < 1.0:
            raise ValueError(
                "phrase captions show the whole phrase at once; set upcoming_word_opacity: 1 "
                "or mode: karaoke"
            )
        return self

    @field_validator("emphasis_words")
    @classmethod
    def _emphasis_words(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        for value in values:
            word = value.strip()
            if not word or any(ch.isspace() for ch in word):
                raise ValueError(
                    f"emphasis_words entries are single words; got {value!r}. "
                    "List each word of a phrase separately."
                )
            if word not in cleaned:
                cleaned.append(word)
        return cleaned

    @field_validator(
        "text_color", "background_color", "outline_color", "highlight_color", "emphasis_color"
    )
    @classmethod
    def _colour(cls, value: str) -> str:
        if len(value) != 7 or not value.startswith("#"):
            raise ValueError("must be a #RRGGBB colour")
        try:
            int(value[1:], 16)
        except ValueError as exc:
            raise ValueError("must be a #RRGGBB colour") from exc
        return value.upper()


class StoryCaptionConfig(BaseModel):
    """The sentence of a `text_story` reel: one per shot, not a spoken cue."""

    model_config = ConfigDict(extra="forbid")

    font_size_pct: float = Field(default=5.0, ge=2.0, le=12.0)
    position: Literal["center", "top", "lower_safe_zone"] = "center"


class MusicBedConfig(BaseModel):
    """The project's levels and ducking for a music bed, the defaults of `audio bed`.

    Levels are loudness in the finished file (LUFS), where the voice sits at
    the render's target; empty keeps the raw `--gain-db` of `audio bed`.
    """

    model_config = ConfigDict(extra="forbid")

    under_speech_lufs: float | None = Field(default=None, ge=-60.0, le=-16.0)
    under_endcard_lufs: float | None = Field(default=None, ge=-60.0, le=-14.0)
    duck_threshold_db: float = Field(default=-30.0, ge=-60.0, le=0.0)
    duck_ratio: float = Field(default=8.0, ge=1.0, le=20.0)
    duck_attack_ms: int = Field(default=20, ge=1, le=1000)
    duck_release_ms: int = Field(default=400, ge=50, le=4000)

    @model_validator(mode="after")
    def _endcard_needs_speech(self) -> MusicBedConfig:
        if self.under_endcard_lufs is not None and self.under_speech_lufs is None:
            raise ValueError("music_bed.under_endcard_lufs needs music_bed.under_speech_lufs")
        return self


class OpeningPolicy(BaseModel):
    """How a short may open: with content, never with a card.

    `content_first` is the default because a title card, cover or logo at the
    start of the timeline is what a scrolling viewer leaves on: the first
    frame must already show the person or the action, and the first caption
    must already carry the situation.
    """

    model_config = ConfigDict(extra="forbid")

    #: `content_first`: no title card, cover, logo, black or white frame and no
    #: silence beyond `max_leading_silence_s` at the start; an end card only at
    #: the end. `free`: the opening is the editor's call, as before 2.1.
    opening_policy: Literal["content_first", "free"] = "content_first"
    #: Whether a cover image may appear in the timeline at all. The cover is a
    #: separate file set at publication; true is only allowed with `free`.
    cover_in_timeline: bool = False
    #: The first caption starts at 0.0 s and carries the whole first sentence,
    #: up to `first_cue_max_words`, as an explicit exception to the cue limits.
    first_cue_full_sentence: bool = True
    first_cue_max_words: int = Field(default=8, ge=1, le=20)
    #: Longest silence the edit may open with, in seconds.
    max_leading_silence_s: float = Field(default=0.3, ge=0.0, le=3.0)

    @model_validator(mode="after")
    def _cover_needs_free(self) -> OpeningPolicy:
        if self.opening_policy == "content_first" and self.cover_in_timeline:
            raise ValueError(
                "cover_in_timeline: true contradicts opening_policy: content_first; the "
                "cover is a separate file set at publication"
            )
        return self


class ProjectVideoConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    brand_name: str = "Project brand"
    language: str | None = None
    content_language: str | None = None
    font: str = "Lato"
    font_file: str | None = None
    font_fallback: list[str] = Field(default_factory=lambda: ["Noto Sans", "DejaVu Sans"])
    #: The font of a `hook_title` and an `end_teaser`, apart from the captions'
    #: font. Empty means the captions' font.
    title_font: str | None = None
    title_font_file: str | None = None
    brand_colors: list[str] = Field(default_factory=list)
    logo_file: str | None = None
    logo_usage: Literal["none", "optional", "required"] = "none"
    caption_style: CaptionConfig = Field(default_factory=CaptionConfig)
    safe_margins: dict[str, float] = Field(default_factory=dict)
    editing_profile: str = "calm-expert"
    punch_in_intensity: float = Field(default=0.25, ge=0, le=1)
    #: One setting for how much the cut moves: punch-ins, transitions, caption
    #: animation and how many accents `motion suggest` proposes.
    motion_energy: Literal["calm", "lively", "bold"] = "calm"
    #: Visual family of the Remotion layer, in the brand's colours and font.
    style_pack: Literal["editorial", "bold-social", "tech-minimal"] = "editorial"
    broll_density: float = Field(default=0, ge=0, le=1)
    #: The project's own b-roll folder, relative to the project root. Clips are
    #: described in `broll.yaml` beside them (see `motion.broll`).
    broll_library: str | None = None
    #: Extra words a b-roll keyword answers to: {"plac": ["huśtawka", ...]}.
    broll_synonyms: dict[str, list[str]] = Field(default_factory=dict)
    #: The emoji a `sticker` may show. Empty means stickers show only images
    #: from the project; an emoji outside the list is refused.
    sticker_allowlist: list[str] = Field(default_factory=list, max_length=50)
    #: The project's word-to-icon dictionary (YAML, relative to the project
    #: root), e.g. `.social-video/icons.yaml`. `motion suggest` proposes an
    #: `icon` only for a word it lists; see `motion.icons`.
    icon_dictionary: str | None = None
    #: The project's prop library, relative to the project root: PNG/WebP
    #: pictures described in a `props.yaml` beside them. Empty means
    #: `assets/props` (see `motion.props`).
    prop_library: str | None = None
    music_policy: Literal["none", "optional", "required"] = "none"
    #: Levels and ducking for a music bed; see `MusicBedConfig`.
    music_bed: MusicBedConfig = Field(default_factory=lambda: MusicBedConfig())
    sfx_policy: Literal["none", "optional", "required"] = "none"
    #: Voice cleanup. `measured` is the default: the render measures this
    #: recording and applies only the repairs the measurement justifies, each
    #: with a ceiling that keeps the result the same voice. `none` leaves the
    #: audio exactly as recorded; `required` fails an edit it cannot measure.
    #: Every render reports what it changed and how to turn it off.
    audio_cleanup_policy: Literal["none", "measured", "required"] = "measured"
    #: With the voice cleanup on, the most each recording's speech is moved
    #: toward the level the recordings share, either way (dB). Raise it for a
    #: question recorded far quieter than its answer.
    speech_level_max_gain_db: float = Field(default=6.0, ge=0.0, le=15.0)
    #: Picture correction, on the same terms as the voice: `measured` lifts a
    #: dark recording, restores contrast, sharpens an enlarged one and lightly
    #: denoises a heavily compressed one, each only when measured and each
    #: under a ceiling. `none` leaves the picture as recorded; `required`
    #: fails an edit whose picture cannot be measured or corrected.
    picture_policy: Literal["none", "measured", "required"] = "measured"
    #: Whether this project permits sending a text prompt to a cloud image model
    #: for cover and end-card plates. Media is never uploaded either way.
    #: `ask` (the default): each image needs the user's yes for that image.
    #: `optional`/`required`: the project consents. `none`: nothing, ever.
    image_generation_policy: Literal["none", "ask", "optional", "required"] = "ask"
    #: Whether the logo and the brand font file may be uploaded to a Claude
    #: Motion film. They are brand files; `none` keeps them on this machine,
    #: and a film then carries neither. The recording is never uploaded.
    brand_asset_upload: Literal["none", "allowed"] = "none"
    #: How a `label` motion element is drawn. `chip`: a small pill in the top
    #: safe zone, coloured unlike the captions. `scene_frame`: the label is the
    #: title of a frame drawn around the caption band for that scene, so it can
    #: never be read as a caption.
    label_style: Literal["chip", "scene_frame"] = "chip"
    #: The brand's second colour: the scene-frame tab, the list card and the
    #: call-to-action text. Empty means the second entry of `brand_colors`.
    secondary_color: str | None = None
    #: Shorthand for `caption_style.hold_through_pauses`.
    caption_hold_through_pauses: bool | None = None
    #: The opening rules; see `OpeningPolicy`. Absent keys take its defaults.
    opening_policy: Literal["content_first", "free"] = "content_first"
    cover_in_timeline: bool = False
    first_cue_full_sentence: bool = True
    first_cue_max_words: int = Field(default=8, ge=1, le=20)
    max_leading_silence_s: float = Field(default=0.3, ge=0.0, le=3.0)
    #: How a reel is expected to end. `overlay`: an `end_teaser` over the
    #: speaker; `end_card`: an end card; `both`; `none` (the default): no
    #: expectation, nothing is checked.
    end_style: Literal["none", "overlay", "end_card", "both"] = "none"
    #: Words that earn a punch-in when said ("ważne", "zapamiętaj"); `motion
    #: suggest` proposes one on each and `motion qa` notes one said without.
    punch_in_words: list[str] = Field(default_factory=list, max_length=50)
    #: Picture effects (frame in frame, tear, flash...). `off`: none may be
    #: used; `manual`: the plan may use them; `auto`: `motion suggest` also
    #: proposes them at sentence boundaries, within the energy budget.
    motion_effects: Literal["off", "manual", "auto"] = "off"
    #: A credibility line for the post description template ("I have taught
    #: for 12 years"). Never written by the code; only copied from here.
    author_signature: str | None = Field(default=None, max_length=300)
    #: The share call to action of the post description template.
    share_cta: str | None = Field(default=None, max_length=200)
    #: How a `text_story` reel draws its sentences: centred and larger.
    story_caption: StoryCaptionConfig = Field(default_factory=lambda: StoryCaptionConfig())
    #: Where the finished clip is posted. Drives platform safe-zone checks.
    target_platforms: list[str] = Field(default_factory=list)
    default_aspect_ratio: Literal["9:16", "1:1", "16:9"] = "9:16"
    default_resolution: str = "1080x1920"
    default_fps_policy: Literal["30", "60", "30000/1001", "60000/1001"] = "30"
    delivery_output: str | None = None
    model_budget: Literal["economical", "balanced", "quality"] | None = None
    workflow_mode: Literal["guided", "continuous"] | None = None
    #: Where the agent runs relative to the editing engine. `auto` detects it
    #: from the real platform, not from a terminal preference, and is the
    #: default so nothing changes for an agent already running inside WSL.
    runtime_mode: Literal[
        "auto", "wsl-native", "windows-agent-wsl-runtime", "linux-native", "macos-native"
    ] = "auto"
    #: Names the WSL distribution to delegate into, for a machine with more
    #: than one. Ignored outside the hybrid mode.
    wsl_distribution: str | None = None
    brandbook: str | None = None
    editing_guide: str | None = None
    intro: str | None = None
    outro: str | None = None

    @field_validator("brand_colors")
    @classmethod
    def _colours(cls, values: list[str]) -> list[str]:
        return [CaptionConfig._colour(value) for value in values]

    @field_validator("punch_in_words")
    @classmethod
    def _punch_in_words(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        for value in values:
            word = value.strip()
            if not word or any(ch.isspace() for ch in word):
                raise ValueError(f"punch_in_words entries are single words; got {value!r}")
            if word.casefold() not in {w.casefold() for w in cleaned}:
                cleaned.append(word)
        return cleaned

    @field_validator("secondary_color")
    @classmethod
    def _secondary(cls, value: str | None) -> str | None:
        return CaptionConfig._colour(value) if value else None

    @property
    def secondary_colour(self) -> str:
        """`secondary_color`, else the second brand colour, else the caption outline."""
        if self.secondary_color:
            return self.secondary_color
        if len(self.brand_colors) > 1:
            return self.brand_colors[1]
        return self.caption_style.outline_color

    @property
    def hold_through_pauses(self) -> bool:
        if self.caption_hold_through_pauses is not None:
            return self.caption_hold_through_pauses
        return self.caption_style.hold_through_pauses

    @field_validator("safe_margins")
    @classmethod
    def _margins(cls, values: dict[str, float]) -> dict[str, float]:
        allowed = {"top", "right", "bottom", "left"}
        if unknown := set(values) - allowed:
            raise ValueError(f"unsupported safe margin(s): {', '.join(sorted(unknown))}")
        if any(value < 0 or value > 45 for value in values.values()):
            raise ValueError("safe margins must be between 0 and 45 percent")
        return values

    @model_validator(mode="after")
    def _resolution_matches_aspect(self) -> ProjectVideoConfig:
        try:
            width_text, height_text = self.default_resolution.lower().split("x", 1)
            width, height = int(width_text), int(height_text)
        except (ValueError, AttributeError) as exc:
            raise ValueError("default_resolution must look like 1080x1920") from exc
        if width <= 0 or height <= 0 or width % 2 or height % 2:
            raise ValueError("default_resolution must contain positive even dimensions")
        expected = {"9:16": 9 / 16, "1:1": 1, "16:9": 16 / 9}[self.default_aspect_ratio]
        if abs(width / height - expected) > 0.01:
            raise ValueError("default_resolution does not match default_aspect_ratio")
        if self.logo_usage == "required" and not self.logo_file:
            raise ValueError("logo_usage=required requires logo_file")
        self.opening  # noqa: B018 - validates the opening keys together
        self._reject_unfittable_captions(width, height)
        return self

    @property
    def opening(self) -> OpeningPolicy:
        return OpeningPolicy(
            opening_policy=self.opening_policy,
            cover_in_timeline=self.cover_in_timeline,
            first_cue_full_sentence=self.first_cue_full_sentence,
            first_cue_max_words=self.first_cue_max_words,
            max_leading_silence_s=self.max_leading_silence_s,
        )

    def _reject_unfittable_captions(self, width: int, height: int) -> None:
        """Refuse a caption geometry whose own text cannot be drawn.

        This is where the old defect became unrenderable rather than merely
        ugly: a config that asks for more text than the frame can hold used to
        validate and then lose its last words to the compositor's line clamp.
        """
        from social_video.captions.fit import contract_fit_error

        style = self.caption_style
        error = contract_fit_error(
            font_size_pct=style.font_size_pct,
            max_chars_per_cue=style.max_chars_per_cue,
            max_lines=style.max_lines,
            boxed=style.background_style.value != "none",
            width=width,
            height=height,
            horizontal_margin_pct=(
                self.safe_margins.get("left", 6.0) + self.safe_margins.get("right", 6.0)
            ),
        )
        if error:
            raise ValueError(error)

    @property
    def resolution(self) -> tuple[int, int]:
        width, height = self.default_resolution.lower().split("x", 1)
        return int(width), int(height)

    @property
    def fps(self) -> str:
        if self.default_fps_policy in {"30", "60"}:
            return f"{self.default_fps_policy}/1"
        return self.default_fps_policy


class BrandContract(Artifact):
    """Resolved rendering inputs; no heuristic or unresolved profile name remains."""

    contract_version: int = 1
    project_config_path: str
    project_config_sha256: str
    project_root: str
    brand: BrandProfile
    output_width: int
    output_height: int
    output_fps: str
    delivery_output: str | None = None
    resolved_font_file: str | None = None
    #: The `hook_title`/`end_teaser` font file; empty means the captions' font.
    resolved_title_font_file: str | None = None
    resolved_logo_file: str | None = None
    safe_margins: dict[str, float] = Field(default_factory=dict)
    image_generation_enabled: bool = False
    #: The policy as configured; `ask` keeps generation per image and per yes.
    image_generation_policy: Literal["none", "ask", "optional", "required"] = "none"
    #: Compiled from the project config: whether the logo and brand font file
    #: may be uploaded to a Claude Motion film.
    brand_asset_upload: Literal["none", "allowed"] = "none"
    #: Compiled from the project config's opening keys.
    opening: OpeningPolicy = Field(default_factory=OpeningPolicy)
    target_platforms: list[str] = Field(default_factory=list)
    #: Compiled from the project config. A preference recorded for the editor;
    #: the renderer and QA do not enforce it.
    music_policy: Literal["none", "optional", "required"] = "none"
    #: Compiled from the project config: what `audio bed` defaults to.
    music_bed: MusicBedConfig = Field(default_factory=lambda: MusicBedConfig())
    sfx_policy: Literal["none", "optional", "required"] = "none"
    #: Compiled from the project config. `measured` cleans only what this
    #: recording measures as broken; `none` renders the audio as recorded.
    audio_cleanup_policy: Literal["none", "measured", "required"] = "measured"
    #: Compiled from the project config: the levelling's ceiling between recordings.
    speech_level_max_gain_db: float = Field(default=6.0, ge=0.0, le=15.0)
    #: Compiled from the project config. `measured` corrects only what each
    #: recording measures as needing it; `none` renders the picture as recorded.
    picture_policy: Literal["none", "measured", "required"] = "measured"
    #: Compiled from the project config: how the reel is expected to end.
    end_style: Literal["none", "overlay", "end_card", "both"] = "none"
    #: Compiled from the project config; see `ProjectVideoConfig`.
    punch_in_words: list[str] = Field(default_factory=list)
    motion_effects: Literal["off", "manual", "auto"] = "off"
    author_signature: str | None = None
    share_cta: str | None = None
    story_caption: StoryCaptionConfig = Field(default_factory=lambda: StoryCaptionConfig())
    #: The prop library folder, resolved inside the project root.
    prop_library: str | None = None

    def validate_assets(self) -> None:
        for label, value in (
            ("font", self.resolved_font_file),
            ("title font", self.resolved_title_font_file),
            ("logo", self.resolved_logo_file),
        ):
            if value is not None and not Path(value).is_file():
                raise ValueError(f"configured {label} asset no longer exists: {value}")
