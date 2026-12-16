"""A raw recording split into its takes, before any plan is written.

A talking-head session is usually several attempts at the same lines, with a
pause between them. This splits the transcript at those pauses, marks the
stumbles inside each take (the cut finder's doubled words, restarts and
hesitations) and the takes said again later, so the editor sees at a glance
which attempt to keep. Nothing is decided here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from difflib import SequenceMatcher
from itertools import pairwise

from social_video.editorial.cuts import find_cut_candidates
from social_video.motion.anchors import word_key
from social_video.schemas.brand import OutputProfile
from social_video.schemas.plan import CutKind
from social_video.schemas.transcript import Transcript

#: A pause at least this long ends a take.
TAKE_PAUSE_S = 1.2
#: Words compared to tell that a take starts the same lines as an earlier one.
OPENING_WORDS = 8
#: How alike two openings must be to count as the same lines said again.
SAME_LINES = 0.6
#: Stumbles a take is marked with; a long pause is how takes are told apart.
STUMBLES = (CutKind.STUTTER, CutKind.FALSE_START, CutKind.FILLER)


@dataclass
class Take:
    number: int
    start: float
    end: float
    text: str
    #: "cut_off 12.30s: wsp wspólna", one per stumble inside the take.
    marks: list[str] = field(default_factory=list)
    #: The later take that starts with the same lines, if any.
    again_in: int | None = None
    #: The earlier take whose lines this one says again, if any.
    again_of: int | None = None

    @property
    def duration(self) -> float:
        return self.end - self.start

    def to_dict(self) -> dict:
        return {
            "take": self.number,
            "start": round(self.start, 2),
            "end": round(self.end, 2),
            "duration": round(self.duration, 2),
            "text": self.text,
            "marks": list(self.marks),
            "again_in": self.again_in,
            "again_of": self.again_of,
        }


def split_takes(
    transcript: Transcript, profile: OutputProfile, *, min_pause: float = TAKE_PAUSE_S
) -> list[Take]:
    """The takes of a recording, split at pauses of ``min_pause`` or more."""
    words = transcript.words
    if not words:
        return []
    groups: list[list] = [[words[0]]]
    for before, word in pairwise(words):
        if word.start - before.end >= min_pause:
            groups.append([word])
        else:
            groups[-1].append(word)
    takes = [
        Take(
            number=index,
            start=group[0].start,
            end=group[-1].end,
            text=" ".join(w.text for w in group),
        )
        for index, group in enumerate(groups, start=1)
    ]
    stumbles = [
        c for c in find_cut_candidates(transcript, profile).candidates if c.kind in STUMBLES
    ]
    marks = [(c.start, f"{c.kind.value} {c.start:.2f}s" + (f": {c.quote}" if c.quote else ""))
             for c in stumbles]  # fmt: skip
    # A word broken off and said whole ("wsp- wspólna"): the cut finder only
    # knows whole doubled words.
    for before, word in pairwise(words):
        part, whole = word_key(before.text), word_key(word.text)
        if 2 <= len(part) < len(whole) and whole.startswith(part) and word.start - before.end < 1:
            marks.append((before.start, f"cut_off {before.start:.2f}s: {before.text} {word.text}"))
    for take in takes:
        take.marks = [text for at, text in sorted(marks) if take.start <= at < take.end]
    openings = [[word_key(w.text) for w in group[:OPENING_WORDS]] for group in groups]
    for earlier, later in ((a, b) for a in takes for b in takes if b.number > a.number):
        if earlier.again_in is not None or later.again_of is not None:
            continue
        first, second = openings[earlier.number - 1], openings[later.number - 1]
        if min(len(first), len(second)) < 2:
            continue
        if SequenceMatcher(a=first, b=second).ratio() >= SAME_LINES:
            earlier.again_in, later.again_of = later.number, earlier.number
    return takes
