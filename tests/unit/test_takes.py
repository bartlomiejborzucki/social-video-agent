"""A raw recording split into its takes, before any plan is written."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from social_video.editorial.takes import split_takes
from social_video.profiles import load_profile
from social_video.schemas.transcript import TokenType, Transcript, TranscriptToken
from social_video.transcribe.normalize import synthesize_spacing
from tests.conftest import make_video, requires_ffmpeg

#: Kasia answers three times: a stammer, a restart after a pause, then clean.
SESSION = [
    ("Wieczorem", 0.5, 1.0), ("wsp", 1.1, 1.3), ("wspólna", 1.35, 1.9), ("kąpiel.", 1.95, 2.5),
    ("Wieczorem", 5.0, 5.5), ("wspólna", 5.6, 6.1), ("kąpiel", 6.15, 6.6), ("i", 6.65, 6.7),
    ("bajka.", 6.75, 7.3),
    ("Potem", 10.0, 10.4), ("już", 10.45, 10.7), ("cisza.", 10.75, 11.3),
]  # fmt: skip


def _transcript() -> Transcript:
    tokens = [TranscriptToken(type=TokenType.WORD, text=t, start=s, end=e) for t, s, e in SESSION]
    return Transcript(
        source_id="odpowiedz", source_fingerprint="x", duration=12.0, provider="test",
        provider_model="base", tokens=synthesize_spacing(tokens),
    )  # fmt: skip


def test_a_session_splits_at_long_pauses_and_marks_stumbles_and_repeats() -> None:
    takes = split_takes(_transcript(), load_profile("talking-head"))

    assert [(t.number, t.start, t.end) for t in takes] == [
        (1, 0.5, 2.5), (2, 5.0, 7.3), (3, 10.0, 11.3)]  # fmt: skip
    assert takes[0].text == "Wieczorem wsp wspólna kąpiel."
    assert takes[0].marks == ["cut_off 1.10s: wsp wspólna"]
    assert takes[1].marks == [] and takes[2].marks == []
    assert (takes[0].again_in, takes[1].again_of) == (2, 1), "the same lines, said again"
    assert takes[2].again_of is None
    assert [t.number for t in split_takes(_transcript(), load_profile("talking-head"),
                                          min_pause=5.0)] == [1]  # fmt: skip


@requires_ffmpeg
def test_the_cli_lists_the_takes_and_draws_one_frame_each(tmp_path: Path, monkeypatch) -> None:
    from social_video.cli import app

    source = make_video(tmp_path / "odpowiedz.mp4", width=320, height=240, duration=12.0)
    monkeypatch.setattr("social_video.pipeline.stage_transcribe", lambda *a, **k: _transcript())
    workspace = tmp_path / "edit"

    result = CliRunner().invoke(
        app, ["sources", "takes", str(source), "-w", str(workspace), "--json"]
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert [t["take"] for t in payload["takes"]] == [1, 2, 3]
    assert payload["takes"][1]["again_of"] == 1
    sheet = Path(payload["contact_sheet"])
    assert sheet == workspace / "takes" / "odpowiedz-takes.png" and sheet.is_file()
    text = CliRunner().invoke(
        app, ["sources", "takes", str(source), "-w", str(workspace), "--no-sheet"]
    )
    assert "take  2" in text.output and "says take 1 again" in text.output
    assert "stumble" in text.output
