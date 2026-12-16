"""`compile --force` puts the effects of `motion sfx` back on the new timeline."""

from __future__ import annotations

from pathlib import Path

from social_video.motion.sfx import resync_sfx, sync_sfx
from social_video.schemas.edl import EDL, EDLRange, SoundEffect
from social_video.schemas.motion import MotionElement, MotionPlan


def _library(tmp_path: Path) -> Path:
    library = tmp_path / "efekty"
    library.mkdir()
    for name in ("whoosh.wav", "pop.wav"):
        (library / name).write_bytes(b"x")  # unmeasurable: no lift
    return library


def _plan(start: float) -> MotionPlan:
    stat = MotionElement(type="stat", start=start, end=start + 2, text="3 razy", reason="r")
    return MotionPlan(rationale="Pytanie Ani, odpowiedź Kasi.", elements=[stat])


def test_effects_from_motion_sfx_are_placed_again_at_the_level_asked(tmp_path: Path) -> None:
    library = _library(tmp_path)
    old, _ = sync_sfx(EDL(ranges=[EDLRange(source="pytanie", start=0, end=12)]), _plan(3.0),
                      library, gain_db=-14.0)  # fmt: skip
    hand = SoundEffect(path=str(library / "pop.wav"), at=7.0, reason="Klaps po odpowiedzi.")
    old = old.model_copy(update={"sound_effects": [*old.sound_effects, hand]})
    # The recompiled edit is shorter, and the graphic now enters at 2.0 s.
    new = EDL(ranges=[EDLRange(source="pytanie", start=1, end=10)])

    updated, placed, notes = resync_sfx(old, new, _plan(2.0))

    assert placed == 1
    assert [(Path(e.path).name, e.at, e.gain_db) for e in updated.sound_effects] == [
        ("pop.wav", 2.0, -14.0)]  # fmt: skip
    assert notes == [
        "1 sound effect(s) placed by hand in the replaced edl.json were timed on its timeline "
        "and are not carried; place them again"
    ]


def test_without_a_plan_or_a_folder_the_effects_are_named_instead(tmp_path: Path) -> None:
    library = _library(tmp_path)
    old, _ = sync_sfx(EDL(ranges=[EDLRange(source="pytanie", start=0, end=12)]), _plan(3.0),
                      library)  # fmt: skip
    new = EDL(ranges=[EDLRange(source="pytanie", start=0, end=10)])

    updated, placed, notes = resync_sfx(old, new, None)
    assert (placed, updated.sound_effects) == (0, [])
    assert "run `motion sfx` again" in notes[0]
    assert resync_sfx(EDL(ranges=new.ranges), new, _plan(2.0)) == (new, 0, [])


def test_a_recompile_saves_the_effects_placed_again(tmp_path: Path) -> None:
    from social_video.cli.media import _with_effects
    from social_video.schemas.base import load_artifact, save_artifact
    from social_video.workspace.layout import Workspace

    ws = Workspace.at(tmp_path / "edit").ensure()
    save_artifact(_plan(2.0), ws.motion_plan)
    old, _ = sync_sfx(EDL(ranges=[EDLRange(source="pytanie", start=0, end=12)]), _plan(3.0),
                      _library(tmp_path))  # fmt: skip
    rebuilt = EDL(ranges=[EDLRange(source="pytanie", start=1, end=10)])
    save_artifact(rebuilt, ws.edl)

    edl, notes = _with_effects(rebuilt, old, ws)

    assert [e.at for e in load_artifact(EDL, ws.edl).sound_effects] == [2.0], "saved"
    assert edl.sound_effects and notes == [
        "1 sound effect(s) from `motion sfx` placed again on the new timeline"]  # fmt: skip
    assert _with_effects(rebuilt, None, ws) == (rebuilt, [])
