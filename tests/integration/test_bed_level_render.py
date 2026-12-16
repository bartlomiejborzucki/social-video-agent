"""A bed level given in LUFS lands there in the file, however loud the recording."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from social_video.edl.render import render_edl
from social_video.schemas.edl import EDL, AudioBed, EDLRange
from social_video.sources import build_manifest
from tests.conftest import ffmpeg, requires_ffmpeg

pytestmark = [pytest.mark.integration, pytest.mark.slow, requires_ffmpeg]


def _talk(path: Path, gain_db: float) -> Path:
    """A 'recording': a picture and a 440 Hz voice at the given level."""
    ffmpeg(
        "-f", "lavfi", "-i", "testsrc=size=640x360:rate=30:duration=6",
        "-f", "lavfi", "-i", f"sine=frequency=440:duration=6,volume={gain_db}dB",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
        "-c:a", "aac", "-shortest", str(path),
    )  # fmt: skip
    return path


def _music(path: Path) -> Path:
    ffmpeg("-f", "lavfi", "-i", "sine=frequency=880:duration=12", "-c:a", "aac", str(path))
    return path


def _band_lufs(path: Path, start: float, end: float) -> float:
    """The loudness of the bed's own frequency in a stretch of the file."""
    done = subprocess.run(
        [
            "ffmpeg", "-v", "info", "-ss", str(start), "-t", str(end - start), "-i", str(path),
            "-af", "bandpass=f=880:width_type=q:w=8,bandpass=f=880:width_type=q:w=8,"
            "loudnorm=print_format=json", "-f", "null", "-",
        ],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    block = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", done.stderr, re.DOTALL)[-1]
    return float(json.loads(block)["input_i"])


def _bed(music: Path, **kwargs) -> AudioBed:
    return AudioBed(path=str(music), reason="Podkład pod rozmowę.", **kwargs)


@pytest.mark.parametrize("voice_db", [0.0, -18.0])
def test_the_bed_sits_at_its_target_under_a_loud_and_a_quiet_recording(
    tmp_path: Path, voice_db: float
) -> None:
    talk = _talk(tmp_path / "odpowiedz.mp4", voice_db)
    manifest = build_manifest([talk])
    bed = _bed(_music(tmp_path / "podklad.m4a"), under_speech_lufs=-30.0, under_endcard_lufs=-22.0)
    edl = EDL(ranges=[EDLRange(source=manifest.ids[0], start=0.0, end=4.0)], end_hold=2.0,
              audio_bed=bed)  # fmt: skip

    made = render_edl(edl, manifest, tmp_path / "out.mp4")

    applied = made.audio_bed_applied
    assert applied["under_speech_target_lufs"] == -30.0
    assert abs(applied["under_speech_lufs"] - -30.0) <= 2.0, applied
    assert abs(applied["under_endcard_lufs"] - -22.0) <= 2.0, applied
    # Heard in the file itself, not only in the manifest.
    assert abs(_band_lufs(tmp_path / "out.mp4", 0.5, 3.5) - -30.0) <= 3.0
    assert abs(_band_lufs(tmp_path / "out.mp4", 4.4, 5.6) - -22.0) <= 3.0


def test_ducking_reads_the_finished_voice_so_a_quiet_recording_still_ducks(
    tmp_path: Path,
) -> None:
    talk = _talk(tmp_path / "pytanie.mp4", -24.0)
    manifest = build_manifest([talk])
    music = _music(tmp_path / "podklad.m4a")
    edl = EDL(ranges=[EDLRange(source=manifest.ids[0], start=0.0, end=4.0)], end_hold=2.0)

    ducked = render_edl(
        edl.model_copy(update={"audio_bed": _bed(music, gain_db=-20.0)}),
        manifest,
        tmp_path / "ducked.mp4",
    )

    applied = ducked.audio_bed_applied
    assert applied["duck"]["key_gain_db"] > 20.0
    # Pulled down under the voice, back up under the end card where nobody speaks.
    assert applied["under_endcard_lufs"] - applied["under_speech_lufs"] > 6.0


def test_one_render_also_writes_the_copy_without_music(tmp_path: Path) -> None:
    from social_video.ffmpeg.probe import probe
    from social_video.pipeline import stage_render
    from social_video.schemas.base import load_artifact
    from social_video.schemas.qa import RenderManifest
    from social_video.workspace.layout import Workspace

    talk = _talk(tmp_path / "odpowiedz.mp4", -6.0)
    manifest = build_manifest([talk])
    ws = Workspace.at(tmp_path / "edit").ensure()
    bed = _bed(_music(tmp_path / "podklad.m4a"), under_speech_lufs=-24.0)
    edl = EDL(ranges=[EDLRange(source=manifest.ids[0], start=0.0, end=4.0)], audio_bed=bed)
    from social_video.schemas.workflow import Renderer

    out = stage_render(edl, manifest, ws, quality="preview", renderer=Renderer.FFMPEG,
                       music_variant=True)  # fmt: skip

    quiet = out.with_name("preview-no-music.mp4")
    assert quiet.is_file()
    record = load_artifact(RenderManifest, ws.renders / "preview.manifest.json")
    assert record.no_music_output == str(quiet) and record.no_music_sha256
    assert abs(probe(quiet).duration - probe(out).duration) < 0.05
    # No bed in the copy; the bed is in the render.
    assert _band_lufs(quiet, 0.5, 3.5) < -50.0
    assert _band_lufs(out, 0.5, 3.5) > -30.0
