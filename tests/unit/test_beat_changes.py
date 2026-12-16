"""A scene renamed inside one plan item: its label changes without a split."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from social_video.editorial.compile import compile_plan
from social_video.motion.layout import labels_from_beats, pin_labels
from social_video.profiles import load_profile
from social_video.schemas.plan import EditPlan, PlanAction, PlanBeatChange, PlanItem
from social_video.schemas.transcript import TokenType, Transcript, TranscriptToken
from social_video.transcribe.normalize import synthesize_spacing

#: Ania asks and Kasia answers in one take, with no pause to cut at.
WORDS = [("Ania", 1.0, 1.3), ("pyta:", 1.35, 1.8), ("co", 1.85, 2.0), ("dalej?", 2.05, 2.5),
         ("Kasia", 2.6, 2.95), ("mówi:", 3.0, 3.4), ("odpocznij,", 3.45, 4.1),
         ("a", 4.15, 4.2), ("potem", 4.25, 4.6), ("odpocznij.", 4.65, 5.4)]  # fmt: skip


def _take() -> Transcript:
    tokens = [TranscriptToken(type=TokenType.WORD, text=t, start=s, end=e) for t, s, e in WORDS]
    return Transcript(
        source_id="pytanie", source_fingerprint="x", duration=8.0, provider="test",
        tokens=synthesize_spacing(tokens),
    )  # fmt: skip


def _item(*changes: PlanBeatChange) -> PlanItem:
    return PlanItem(action=PlanAction.KEEP, source="pytanie", start=1.0, end=5.4,
                    beat="Pytanie Ani", beat_changes=list(changes))  # fmt: skip


def _compile(*changes: PlanBeatChange):
    plan = EditPlan(goal="Pytanie i odpowiedź.", items=[_item(*changes)])
    return compile_plan(plan, _take(), load_profile("talking-head"))


def test_a_beat_change_on_a_word_gives_the_item_two_labels() -> None:
    edl = _compile(PlanBeatChange(at_word="Kasia", beat="Odpowiedź Kasi"))

    assert len(edl.ranges) == 1, "the item is not split"
    assert [(c.at, c.beat) for c in edl.ranges[0].beat_changes] == [(2.6, "Odpowiedź Kasi")]
    made, skipped = labels_from_beats(edl)
    offset = edl.ranges[0].start
    assert [(m.text, m.start, m.end) for m in made] == [
        ("Pytanie Ani", 0.0, pytest.approx(2.6 - offset, abs=1e-3)),
        (
            "Odpowiedź Kasi",
            pytest.approx(2.6 - offset, abs=1e-3),
            pytest.approx(edl.ranges[0].end - offset, abs=1e-3),
        ),
    ]
    assert not skipped
    # A recompile moves the label to the scene it names.
    moved = made[1].model_copy(update={"start": 0.5, "end": 1.5})
    pinned, _notes = pin_labels([made[0], moved], edl)
    assert [p.start for p in pinned] == [0.0, pytest.approx(2.6 - offset, abs=1e-3)]


def test_a_beat_change_counts_its_word_inside_the_item_or_takes_a_moment() -> None:
    edl = _compile(PlanBeatChange(at_word="odpocznij.", occurrence=2, beat="Druga rada"),
                   PlanBeatChange(at_source=2.6, beat="Odpowiedź Kasi"))  # fmt: skip
    assert [(c.at, c.beat) for c in edl.ranges[0].beat_changes] == [
        (2.6, "Odpowiedź Kasi"), (4.65, "Druga rada")]  # fmt: skip
    assert [m.text for m in labels_from_beats(edl)[0]] == [
        "Pytanie Ani", "Odpowiedź Kasi", "Druga rada"]  # fmt: skip

    with pytest.raises(ValueError, match=r"'odpocznij\.' \(occurrence 3\), which is said 2"):
        _compile(PlanBeatChange(at_word="odpocznij.", occurrence=3, beat="Trzecia"))


def test_a_beat_change_is_placed_once_and_inside_a_kept_item() -> None:
    with pytest.raises(ValidationError, match="at_word or at_source"):
        PlanBeatChange(beat="Odpowiedź Kasi")
    with pytest.raises(ValidationError, match="outside the item"):
        _item(PlanBeatChange(at_source=6.0, beat="Odpowiedź Kasi"))
    with pytest.raises(ValidationError, match="this item is dropped"):
        PlanItem(action=PlanAction.DROP, source="pytanie", start=1.0, end=2.0,
                 beat_changes=[PlanBeatChange(at_source=1.5, beat="Nic")])  # fmt: skip
