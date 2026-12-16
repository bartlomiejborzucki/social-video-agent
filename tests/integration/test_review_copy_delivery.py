"""`deliver --review-copy`: the set a person watches before approving."""

from __future__ import annotations

from pathlib import Path

import pytest

from social_video.delivery import deliver_workspace
from social_video.errors import ValidationError
from social_video.pipeline import stage_render
from social_video.schemas.base import load_artifact, save_artifact
from social_video.schemas.delivery import DeliveryManifest
from social_video.schemas.edl import EDL, AudioBed, EDLRange
from social_video.schemas.workflow import Renderer
from social_video.sources import build_manifest
from social_video.workspace.layout import Workspace
from tests.conftest import ffmpeg, make_video, requires_ffmpeg

pytestmark = [pytest.mark.integration, pytest.mark.slow, requires_ffmpeg]


def test_a_review_copy_is_the_latest_render_with_and_without_music(tmp_path: Path) -> None:
    answer = make_video(tmp_path / "odpowiedz.mp4", width=360, height=640, duration=3.0)
    music = tmp_path / "podklad.m4a"
    ffmpeg("-f", "lavfi", "-i", "sine=frequency=880:duration=6", "-c:a", "aac", str(music))
    manifest = build_manifest([answer])
    ws = Workspace.at(tmp_path / "edit").ensure()
    save_artifact(manifest, ws.source_manifest)
    bed = AudioBed(path=str(music), under_speech_lufs=-26.0, reason="Podkład.")
    edl = EDL(name="kasia-odpowiada", ranges=[EDLRange(source=manifest.ids[0], start=0, end=2)],
              audio_bed=bed)  # fmt: skip
    save_artifact(edl, ws.edl)
    stage_render(edl, manifest, ws, quality="preview", renderer=Renderer.FFMPEG,
                 music_variant=True)  # fmt: skip
    destination = tmp_path / "do-przegladu"

    asked = {"with_captions": True, "srt": False, "vtt": False, "poster": False,
             "allow_temporary": True, "review_copy": True}  # fmt: skip
    with pytest.raises(ValidationError, match="--no-captions come after approval"):
        deliver_workspace(ws, destination, no_captions=True, **asked)  # type: ignore[arg-type]

    made = deliver_workspace(ws, destination, no_captions=False, max_size_mb=5,
                             **asked)  # type: ignore[arg-type]  # fmt: skip

    names = sorted(Path(item.path).name for item in made.items if item.kind == "video")
    assert names == ["kasia-odpowiada-REVIEW-no-music.mp4", "kasia-odpowiada-REVIEW.mp4"]
    assert made.review_copy is True
    assert all(item.size_limit_bytes == 5_000_000 for item in made.items)
    saved = load_artifact(DeliveryManifest, destination / "review-manifest.json")
    assert saved.review_copy and "review copy" in saved.posting_notes[0]
    # Nothing that Stage 5 could mistake for its own delivery.
    assert not (destination / "delivery-manifest.json").exists()
    assert not ws.delivery_manifest.exists()
