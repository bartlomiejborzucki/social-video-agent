"""Versioned Stage 5 delivery manifest."""

from __future__ import annotations

from pydantic import Field

from social_video.schemas.base import Artifact


class DeliveryItem(Artifact):
    kind: str
    path: str
    size_bytes: int = Field(ge=0)
    format: str
    sha256: str
    qa_status: str
    qa_report: str | None = None
    qa_report_sha256: str | None = None
    #: An opening variant's name, its opening line (text axis), what it
    #: varies and what it tests (`motion variants`).
    variant: str | None = None
    variant_text: str | None = None
    variant_axis: str | None = None
    variant_hypothesis: str | None = None
    #: Opening QA of this variant's own file; None for the main video.
    variant_opening_ready: bool | None = None
    variant_opening_issues: list[str] = Field(default_factory=list)
    #: Set when the delivery had a size limit: the limit, and the video
    #: bitrate of the two-pass encode that met it (None: it already fitted).
    size_limit_bytes: int | None = None
    video_bitrate_kbps: int | None = None
    av_error_ms: float | None = None


class DeliveryManifest(Artifact):
    delivery_version: int = 1
    #: A set made for a person to review before approval (`deliver
    #: --review-copy`): named -REVIEW, and never accepted as Stage 5.
    review_copy: bool = False
    workspace: str
    destination: str
    edl_path: str
    edl_sha256_before: str
    edl_sha256_after: str
    items: list[DeliveryItem] = Field(default_factory=list)
    #: The cover, delivered as its own file and set at publication on each
    #: platform; it is never in the timeline.
    cover_path: str | None = None
    #: The hook check of the delivered video: score and the fixes it suggests.
    hook_check: str | None = None
    hook_check_fixes: list[str] = Field(default_factory=list)
    #: Opening QA of the delivered video (`analysis/opening-qa.json`). All
    #: optional, so manifests written before 2.1 still load.
    first_frame_is_content: bool | None = None
    first_frame_note: str | None = None
    first_cue_start_s: float | None = None
    first_cue_text: str | None = None
    leading_silence_s: float | None = None
    cover_in_timeline: bool | None = None
    time_to_first_situation_s: float | None = None
    end_card_only_at_end: bool | None = None
    #: False when a content-first opening rule is broken: the delivery is not
    #: ready, and `opening_issues` says what to fix.
    opening_ready: bool | None = None
    opening_issues: list[str] = Field(default_factory=list)
    #: Advisory opening findings (late speech, a late hook title); never blocking.
    opening_warnings: list[str] = Field(default_factory=list)
    #: Short-form practices that measure (`reel-check`): advisory, never
    #: blocking. "passed/total" and what to consider.
    reel_check: str | None = None
    reel_check_warnings: list[str] = Field(default_factory=list)
    #: Delivered opening variants are not an A/B test once posted organically.
    variant_comparison_caveat: str | None = None
    #: Which delivered video goes to which platform (with the bed mixed in, or
    #: without it where the sound is added in the app), and the caution about
    #: music in commercial posts. Advice for the person posting; never a gate.
    posting_notes: list[str] = Field(default_factory=list)
