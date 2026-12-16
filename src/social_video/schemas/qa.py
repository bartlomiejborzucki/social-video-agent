"""QA reporting.

Checks are mechanical first. Visual inspection is targeted at what the
mechanical checks flag, rather than being the primary mechanism.

Upstream's self-evaluation is prompt text with no implementation: it asks a
vision model to spot a 30 ms audio pop in a filmstrip, and the waveform image
it inspects is normalised per window, which hides exactly the pops it is
looking for.
"""

from __future__ import annotations

from enum import Enum

from pydantic import Field, computed_field

from social_video.schemas.base import Artifact


class QASeverity(str, Enum):
    #: Definitely wrong. Blocks delivery.
    ERROR = "error"
    #: Probably wrong, or worth a look.
    WARNING = "warning"
    #: Informational measurement.
    INFO = "info"


class QACheck(Artifact):
    """One check and what it found."""

    name: str
    severity: QASeverity
    passed: bool
    message: str
    #: Where in the output this applies, when it is localised.
    at: float | None = Field(default=None, ge=0.0)
    #: Measured value and what was expected, when numeric.
    measured: float | None = None
    expected: float | None = None
    #: Diagnostic image generated for this finding, if any.
    artifact: str | None = None
    accepted: bool = False


class QAReport(Artifact):
    """The result of inspecting one rendered output."""

    output: str = Field(description="Path to the rendered file that was checked.")
    edl: str | None = None
    #: Which repair attempt produced this. Persisted so the loop cannot run away.
    attempt: int = Field(default=1, ge=1)
    max_attempts: int = Field(default=3, ge=1)
    checks: list[QACheck] = Field(default_factory=list)
    artifacts: list[str] = Field(default_factory=list)

    @property
    def errors(self) -> list[QACheck]:
        return [c for c in self.checks if not c.passed and c.severity is QASeverity.ERROR]

    @property
    def warnings(self) -> list[QACheck]:
        return [
            c
            for c in self.checks
            if not c.passed and c.severity is QASeverity.WARNING and not c.accepted
        ]

    @property
    def passed(self) -> bool:
        return not self.errors

    @computed_field
    def status(self) -> str:
        if self.errors:
            return "failed"
        if self.warnings:
            return "passed_with_warnings"
        return "passed"

    @property
    def exhausted(self) -> bool:
        """Whether the repair budget is spent and remaining issues must be reported."""
        return self.attempt >= self.max_attempts


class RenderManifest(Artifact):
    """Exactly what was rendered, and how. Makes a render reproducible."""

    output: str
    edl: str
    rendered_at: str = Field(description="ISO 8601 timestamp.")
    duration: float = Field(ge=0.0)
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    frame_rate: str
    #: Set when the output rate differs from the source rate, and why.
    frame_rate_converted_from: str | None = None
    #: Wall-clock seconds the render took on this machine.
    render_seconds: float | None = Field(default=None, ge=0.0)
    video_codec: str = "h264"
    audio_codec: str = "aac"
    crf: int | None = None
    preset: str | None = None
    loudness_target_lufs: float | None = None
    sources_used: list[str] = Field(default_factory=list)
    tool_versions: dict[str, str] = Field(default_factory=dict)
    brand_contract_sha256: str | None = None
    caption_style: dict = Field(default_factory=dict)
    #: Which compositor drew the captions, and which contracted caption features
    #: it actually applied. Recording the intent alone would make brand QA
    #: tautological: it would compare the contract against itself.
    caption_renderer: str = ""
    caption_features: list[str] = Field(default_factory=list)
    #: Measured caption geometry, as drawn. `caption_style` above is the
    #: contract's own intent, so it cannot show a caption that overflowed or
    #: was shortened; these numbers can. Empty for renderers that do not
    #: measure (libass wraps internally and never truncates).
    caption_layout: dict = Field(default_factory=dict)
    captions_burned: bool = False
    logo_applied: bool = False
    #: What was actually mixed under the speech, so policy can be checked
    #: against evidence rather than against the EDL's own intent.
    audio_bed_applied: dict = Field(default_factory=dict)
    sound_effects_applied: int = Field(default=0, ge=0)
    #: The same render without its music bed, written beside it: the same
    #: picture, the speech and effects normalised on their own.
    no_music_output: str | None = None
    no_music_sha256: str | None = None
    #: The voice-cleanup policy in force, and what the measurement justified.
    #: Recorded so a listener can tell what was changed and turn it off, and so
    #: QA can check the repair against its ceilings rather than against intent.
    audio_cleanup_policy: str = "none"
    audio_cleanup_applied: dict = Field(default_factory=dict)
    #: The picture correction policy this render ran under, and what it did to
    #: each recording: the measurements, the steps applied and skipped, and
    #: the ceilings in force (`edl/picture.py`).
    picture_policy: str = "none"
    picture_applied: dict = Field(default_factory=dict)
    brand_safe_margins: dict[str, float] = Field(default_factory=dict)
    #: Claude Motion segments composited into this render, as found on disk
    #: at render time: film, scene, file hash, and the brand facts recorded
    #: when the film was specified and imported. Brand QA checks these, not
    #: the registry's own claims.
    motion_film_segments: list[dict] = Field(default_factory=list)
    #: The technical base a compositor drew over. Its audio is the edit's
    #: audio, so QA measures the delivered sync against it.
    base_render: str | None = None
    #: Each sticker drawn: its emoji with the font, licence and source that
    #: drew it, or the project image.
    stickers_applied: list[dict] = Field(default_factory=list)
    #: Each icon drawn: its name, the set, version, licence and source, and the
    #: SHA-256 of the SVG file that drew it.
    icons_applied: list[dict] = Field(default_factory=list)
    #: Each component written for this reel that passed its checks and was
    #: drawn (with its SHA-256), and each one left out with the reasons.
    custom_applied: list[dict] = Field(default_factory=list)
    custom_rejected: list[dict] = Field(default_factory=list)
    #: Each prop drawn: its id, file, SHA-256 and the rights props.yaml gives.
    props_applied: list[dict] = Field(default_factory=list)
    #: Each picture effect drawn: type, time, and ``mask: none`` for the
    #: ones laid over the whole frame without cutting the person out.
    effects_applied: list[dict] = Field(default_factory=list)
    #: How the render ended: an end teaser drawn over the speaker (overlay),
    #: an end card, and whether anything (CTA, teaser, card) was on screen in
    #: the last seconds. Brand QA checks the contract's `end_style` here.
    ending_applied: dict = Field(default_factory=dict)
    #: The hook title drawn, if any: its start and text.
    hook_title_applied: dict = Field(default_factory=dict)
