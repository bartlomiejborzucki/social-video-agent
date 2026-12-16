"""Validated supervising-editor handoff."""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_serializer, model_validator

from social_video.schemas.base import Artifact


class EditorialQAStatus(str, Enum):
    APPROVED = "approved"
    CHANGES_REQUESTED = "changes_requested"


class EditorialArtifact(str, Enum):
    EDL = "edl"
    CAPTIONS = "captions"
    STYLE = "style"


class EditorialFix(BaseModel):
    model_config = ConfigDict(extra="forbid")

    artifact: EditorialArtifact = EditorialArtifact.EDL
    path: str = Field(description="Exact artifact field to change, e.g. ranges[2].end.")
    value: Any
    reason: str = ""


class EditorialQA(Artifact):
    status: EditorialQAStatus
    fixes: list[EditorialFix] = Field(default_factory=list)
    #: Who approved the edit and when (`workflow approve`): a person's name,
    #: never the agent's. Optional, so reviews written before stay valid.
    approved_by: str | None = Field(default=None, max_length=120)
    approved_at: str | None = None
    note: str = Field(default="", max_length=2000)
    #: The video that person watched, and its SHA-256, so the approval names
    #: a file rather than "the preview at some point".
    reviewed_video: str | None = None
    reviewed_video_sha256: str | None = None

    @model_serializer(mode="wrap")
    def _only_given_approval(self, handler: Any) -> dict[str, Any]:
        """A review without a recorded approver keeps its two-key shape."""
        data = handler(self)
        for key in (
            "approved_by",
            "approved_at",
            "note",
            "reviewed_video",
            "reviewed_video_sha256",
        ):
            if data.get(key) in (None, ""):
                data.pop(key, None)
        return data

    @model_validator(mode="after")
    def _status_matches_fixes(self) -> EditorialQA:
        if self.status is EditorialQAStatus.APPROVED and self.fixes:
            raise ValueError("approved requires fixes=[]")
        if self.status is EditorialQAStatus.CHANGES_REQUESTED and not self.fixes:
            raise ValueError("changes_requested requires at least one fix")
        return self
