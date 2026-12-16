"""Compiling an edit plan into an EDL.

The plan says what to keep and drop in the language of the content. This turns
that into exact ranges, with every boundary snapped to a word edge and every
decision's reason carried through so the EDL stays readable.
"""

from __future__ import annotations

from social_video.editorial.acoustic import AcousticEdges
from social_video.editorial.boundaries import SnapResult, snap_range, text_in
from social_video.schemas.brand import OutputProfile
from social_video.schemas.edl import (
    CONTINUOUS,
    EDL,
    PUNCH,
    BeatChange,
    EDLRange,
    ReframeMode,
    VisualFillStrategy,
)
from social_video.schemas.plan import EditPlan, PlanAction, PlanItem
from social_video.schemas.transcript import Transcript


def keep_intervals(plan: EditPlan, duration: float) -> list[tuple[float, float, str]]:
    """Work out what survives, as (start, end, reason) triples.

    Explicit keeps win when the plan has any; otherwise everything survives
    except what the plan drops. Both styles are useful: a mechanical pass
    naturally expresses itself as drops, while an agent selecting the best
    moments expresses itself as keeps.
    """
    keeps = [i for i in plan.items if i.action in (PlanAction.KEEP, PlanAction.TIGHTEN)]
    # Accepted cut candidates are subtracted after snapping, in compile_plan.
    drops = [i for i in plan.items if i.action is PlanAction.DROP and not i.cut]

    if keeps:
        ordered = sorted(keeps, key=lambda i: (i.order if i.order is not None else 0, i.start))
        return [(i.start, i.end, i.reason) for i in ordered]

    if not drops:
        return [(0.0, duration, "whole source kept")]

    intervals: list[tuple[float, float, str]] = []
    cursor = 0.0
    for drop in sorted(drops, key=lambda i: i.start):
        if drop.start > cursor:
            intervals.append((cursor, drop.start, ""))
        cursor = max(cursor, drop.end)
    if cursor < duration:
        intervals.append((cursor, duration, ""))
    return [(s, e, r) for s, e, r in intervals if e - s > 0.05]


def is_multi_source(plan: EditPlan, primary: str) -> bool:
    """Whether the plan keeps more than the primary recording, or mixes them."""
    return any(
        item.source != primary or item.audio_source is not None or item.reframe is not None
        for item in plan.kept
    )


def compile_plan(
    plan: EditPlan,
    transcript: Transcript,
    profile: OutputProfile,
    *,
    source_id: str | None = None,
    reframe_mode: ReframeMode | None = None,
    name: str = "main",
    transcripts: dict[str, Transcript] | None = None,
    edges: AcousticEdges | None = None,
) -> EDL:
    """Turn a plan into a renderable EDL with word-aligned boundaries.

    A plan whose kept items come from several recordings -- or put one
    recording's voice under another's picture, or fix an item's framing --
    is compiled item by item, in ``order``, each against the transcript of the
    recording it keeps the words of (``transcripts``, by source id).

    With ``edges``, each range's outer edges then move from the word times to
    where the speech is heard to start and stop; the moves are kept on it.
    """
    sid = source_id or transcript.source_id
    if is_multi_source(plan, sid):
        known = {sid: transcript, **(transcripts or {})}
        return _compile_items(
            plan, known, profile, reframe_mode=reframe_mode, name=name, edges=edges
        )
    duration = transcript.duration
    intervals = keep_intervals(plan, duration)
    # A kept item's beat names its scene; labels are pinned to scenes by it.
    beats = {(item.start, item.end): item.beat for item in plan.kept if item.beat}
    looks = {(item.start, item.end): _look(item) for item in plan.kept}
    cuts = sorted(
        (item.start, item.end, item.cut)
        for item in plan.items
        if item.action is PlanAction.DROP and item.cut is not None
    )

    forced_at = {
        (item.start, item.end): _forced_padding(item, profile.cut_padding)
        for item in plan.kept
        if item.force_cut
    }
    raw = [snap_range(transcript, s, e, padding=0.0, source_duration=duration)
           for s, e, _ in intervals]  # fmt: skip
    start_pads, end_pads = _seam_pads(
        raw, [forced_at.get((s, e)) for s, e, _ in intervals], [True] * len(intervals),
        [s for s, _, _ in intervals],
    )  # fmt: skip

    ranges: list[EDLRange] = []
    forced: set[int] = set()
    for number, (start, end, reason) in enumerate(intervals):
        snapped = snap_range(
            transcript,
            start,
            end,
            padding=profile.cut_padding,
            source_duration=duration,
            start_padding=start_pads[number],
            end_padding=end_pads[number],
        )
        if snapped.end - snapped.start < 0.08:
            continue
        because = reason or _describe(snapped.start_reason, snapped.end_reason)
        low, high = snapped.start, snapped.end
        if edges is not None:
            low, high = edges.refine(transcript, low, high, padding=profile.cut_padding)
            low, high = _keep_forced_edges(low, high, snapped, start_pads[number], end_pads[number])
            because += _edge_note(snapped.start, snapped.end, low, high)
        if start_pads[number] is not None:
            forced.add(len(ranges))
            because += f"; cut forced at the join before it (padding {start_pads[number]:.2f}s)"
        # A cut candidate's span is already word-aligned and already includes
        # the right amount of silence, so it is removed exactly, not re-snapped:
        # snapping could pull a short filler's edge back over the filler.
        for piece_start, piece_end, removed in _subtract(low, high, cuts):
            if piece_end - piece_start < 0.08:
                continue
            quote = text_in(transcript, piece_start, piece_end)
            ranges.append(
                EDLRange(
                    source=sid,
                    start=round(piece_start, 4),
                    end=round(piece_end, 4),
                    # Carry the transcribed track through, so the render and the
                    # captions describe the same audio.
                    audio_track=transcript.audio_track,
                    quote=quote[:300],
                    reason=because + (f"; then {', '.join(removed)} removed" if removed else ""),
                    beat=beats.get((start, end), ""),
                    **looks.get((start, end), {}),
                )
            )

    ranges = place_beat_changes(plan, ranges, {sid: transcript}, only=sid)
    if not ranges:
        # Never emit an empty EDL: it would fail schema validation with a less
        # useful message than this one.
        raise ValueError(
            "the plan removes everything; nothing would be left to render. "
            "Check the drop spans in edit-plan.json."
        )

    ranges = join_seams(ranges, profile.min_cut_gap, forced=forced)
    _check_tail(edges, {sid: transcript}, ranges)
    mode = reframe_mode or ReframeMode(profile.default_reframe)
    return EDL(
        name=name,
        ranges=ranges,
        output_width=profile.width,
        output_height=profile.height,
        default_reframe=mode,
    )


def _compile_items(
    plan: EditPlan,
    transcripts: dict[str, Transcript],
    profile: OutputProfile,
    *,
    reframe_mode: ReframeMode | None,
    name: str,
    edges: AcousticEdges | None = None,
) -> EDL:
    """One range per kept item, from whichever recordings it names."""
    kept = [(n, item) for n, item in enumerate(plan.items) if item in plan.kept]
    ordered = sorted(kept, key=lambda p: (p[1].order if p[1].order is not None else p[0], p[0]))
    cuts = sorted(
        (item.source, item.start, item.end, item.cut)
        for item in plan.items
        if item.action is PlanAction.DROP and item.cut is not None
    )
    missing = sorted(
        {item.sound_source for _n, item in ordered if item.sound_source not in transcripts}
    )
    if missing:
        raise ValueError(
            "no transcript for "
            + ", ".join(repr(m) for m in missing)
            + "; transcribe every recording the plan keeps words from into this workspace"
        )
    raw = [
        snap_range(transcripts[item.sound_source], *item.sound_span, padding=0.0,
                   source_duration=transcripts[item.sound_source].duration)
        for _n, item in ordered
    ]  # fmt: skip
    start_pads, end_pads = _seam_pads(
        raw,
        [_forced_padding(item, profile.cut_padding) if item.force_cut else None
         for _n, item in ordered],
        [k > 0 and ordered[k - 1][1].sound_source == item.sound_source
         for k, (_n, item) in enumerate(ordered)],
        [item.sound_span[0] for _n, item in ordered],
    )  # fmt: skip
    ranges: list[EDLRange] = []
    forced: set[int] = set()
    for position, (number, item) in enumerate(ordered):
        transcript = transcripts[item.sound_source]
        low, high = item.sound_span
        snapped = snap_range(
            transcript, low, high, padding=profile.cut_padding, source_duration=transcript.duration,
            start_padding=start_pads[position], end_padding=end_pads[position],
        )  # fmt: skip
        because = item.reason or _describe(snapped.start_reason, snapped.end_reason)
        low, high = snapped.start, snapped.end
        if edges is not None:
            limit = None
            if item.audio_source is not None:
                limit = low + (item.end - item.start) / item.speed
            low, high = edges.refine(
                transcript, low, high, padding=profile.cut_padding, limit_end=limit
            )
            low, high = _keep_forced_edges(
                low, high, snapped, start_pads[position], end_pads[position]
            )
            because += _edge_note(snapped.start, snapped.end, low, high)
        if start_pads[position] is not None:
            forced.add(len(ranges))
            because += f"; cut forced at the join before it (padding {start_pads[position]:.2f}s)"
        quote = text_in(transcript, low, high)[:300]
        if item.audio_source is not None:
            voice = high - low
            picture = (item.end - item.start) / item.speed
            if voice > picture + 0.001:
                slower = (item.end - item.start) / voice
                raise ValueError(
                    f"plan item {number}: the voice from {item.audio_source!r} lasts "
                    f"{voice:.2f}s but its picture from {item.source!r} only {picture:.2f}s"
                    + (f" at speed {item.speed:g}" if item.speed != 1.0 else "")
                    + f"; extend end to at least {item.start + voice * item.speed:.2f}"
                    + (f" or set speed to {slower:.3f} or less" if slower >= 0.25 else "")
                )
            ranges.append(
                EDLRange(
                    source=item.source,
                    start=item.start,
                    end=round(item.start + voice * item.speed, 4),
                    audio_source=item.audio_source,
                    audio_start=round(low, 4),
                    audio_end=round(high, 4),
                    reason=because + f"; voice from {item.audio_source}",
                    audio_track=transcript.audio_track,
                    beat=item.beat,
                    reframe=item.reframe,
                    quote=quote,
                    **_look(item),
                )
            )
            continue
        own = [(s, e, c) for src, s, e, c in cuts if src == item.source]
        for piece_start, piece_end, removed in _subtract(low, high, own):
            if piece_end - piece_start < 0.08:
                continue
            ranges.append(
                EDLRange(
                    source=item.source,
                    start=round(piece_start, 4),
                    end=round(piece_end, 4),
                    reason=because + (f"; then {', '.join(removed)} removed" if removed else ""),
                    audio_track=transcript.audio_track,
                    beat=item.beat,
                    reframe=item.reframe,
                    quote=text_in(transcript, piece_start, piece_end)[:300],
                    **_look(item),
                )
            )
    if not ranges:
        raise ValueError(
            "the plan removes everything; nothing would be left to render. "
            "Check the kept items in edit-plan.json."
        )
    ranges = join_seams(ranges, profile.min_cut_gap, forced=forced)
    ranges = place_beat_changes(plan, ranges, transcripts)
    _check_tail(edges, transcripts, ranges)
    mode = reframe_mode or ReframeMode(profile.default_reframe)
    return EDL(
        name=name,
        ranges=ranges,
        output_width=profile.width,
        output_height=profile.height,
        default_reframe=mode,
    )


def _forced_padding(item: PlanItem, default: float) -> float:
    return default if item.cut_padding is None else item.cut_padding


def _seam_pads(
    raw: list[SnapResult],
    forced: list[float | None],
    same_take: list[bool],
    starts: list[float],
) -> tuple[list[float | None], list[float | None]]:
    """The padding on each side of every forced join, by position.

    The padding on either side of a forced join is at most half the pause
    between the two items' words, so neither side reaches into the stretch
    the cut removes and nothing is heard twice.
    """
    start_pads: list[float | None] = [None] * len(raw)
    end_pads: list[float | None] = [None] * len(raw)
    for k in range(1, len(raw)):
        pad = forced[k]
        if pad is None:
            continue
        if same_take[k]:
            room = (raw[k].start - raw[k - 1].end) / 2.0
            if room <= 0:
                raise ValueError(
                    f"force_cut on the item at {starts[k]:.2f}s: it starts where the item before "
                    "ends, so there is nothing between them to cut. Leave the stammer between "
                    "the two items."
                )
            pad = min(pad, room)
        start_pads[k] = end_pads[k - 1] = round(pad, 4)
    return start_pads, end_pads


def _keep_forced_edges(
    low: float,
    high: float,
    snapped: SnapResult,
    start_pad: float | None,
    end_pad: float | None,
) -> tuple[float, float]:
    """Acoustic refinement does not move a forced join back over what it removes."""
    if start_pad is not None:
        low = max(low, snapped.start)
    if end_pad is not None:
        high = min(high, snapped.end)
    return low, high


def place_beat_changes(
    plan: EditPlan,
    ranges: list[EDLRange],
    transcripts: dict[str, Transcript],
    *,
    only: str | None = None,
) -> list[EDLRange]:
    """Put each kept item's ``beat_changes`` on the range that holds its moment.

    A word is looked up among those said inside the item, its ``occurrence``
    counted there; a moment the edit cut out is an error that names it. With
    ``only``, the edit is of that one recording, whatever its items call it.
    """
    from social_video.motion.anchors import word_key

    placed: dict[int, list[BeatChange]] = {}
    for number, item in enumerate(plan.items, start=1):
        if not item.beat_changes or item not in plan.kept:
            continue
        low, high = item.sound_span
        recording = only or item.sound_source
        heard = transcripts.get(recording)
        for change in item.beat_changes:
            if change.at_source is not None:
                moment = change.at_source
            else:
                key = word_key(change.at_word or "")
                said = [
                    w.start
                    for w in (heard.words if heard is not None else [])
                    if low <= w.start < high and word_key(w.text) == key
                ]
                if len(said) < change.occurrence:
                    raise ValueError(
                        f"plan item {number}: beat change {change.beat!r} is on "
                        f"{change.at_word!r} (occurrence {change.occurrence}), which is said "
                        f"{len(said)} time(s) in {recording!r} between {low:.2f}s "
                        f"and {high:.2f}s"
                    )
                moment = said[change.occurrence - 1]
            holder = next(
                (
                    index
                    for index, rng in enumerate(ranges)
                    if (rng.audio_source or rng.source) == recording
                    and rng.effective_audio_start <= moment < rng.effective_audio_end
                ),
                None,
            )
            if holder is None:
                raise ValueError(
                    f"plan item {number}: beat change {change.beat!r} at {moment:.2f}s of "
                    f"{recording!r} falls in a part the edit cuts out; move it to a "
                    "moment that is kept"
                )
            placed.setdefault(holder, []).append(
                BeatChange(at=round(moment, 4), beat=change.beat.strip())
            )
    return [
        rng.model_copy(update={"beat_changes": sorted(placed[index], key=lambda c: c.at)})
        if index in placed
        else rng
        for index, rng in enumerate(ranges)
    ]


def join_seams(
    ranges: list[EDLRange], min_gap: float, *, forced: set[int] | frozenset[int] = frozenset()
) -> list[EDLRange]:
    """Close the cuts that remove nothing.

    A plan names its passages one by one -- a beat each -- and two that follow
    each other in the recording were compiled as two ranges with a sliver
    between them, or overlapping where both were padded into the same pause.
    Either is a jump in the picture and a dip in the sound for no gain. Here
    such a pair meets at one moment in the middle of that pause and the second
    range is marked as running on: ``continuous`` when it looks the same,
    ``punch`` when only its framing differs. Beats, quotes and looks stay per
    range, so labels and zooms still land where the plan put them.

    A range whose index is in ``forced`` (its plan item has `force_cut`) is
    never joined to the one before: the pause is short, but it holds a
    stammer to remove.
    """
    joined = list(ranges)
    for index in range(1, len(joined)):
        before, after = joined[index - 1], joined[index]
        if index in forced or not _same_take(before, after):
            continue
        gap = after.start - before.end
        if gap >= min_gap or after.start <= before.start or after.end <= before.end:
            continue
        seam = round((before.end + after.start) / 2.0, 4)
        if seam - before.start < 0.08 or after.end - seam < 0.08:
            continue
        same_look = (before.zoom, before.grade, before.reframe) == (
            after.zoom,
            after.grade,
            after.reframe,
        )
        note = (
            f"; runs on from the range before ({gap * 1000:+.0f} ms apart, so no cut)"
            if same_look
            else f"; the recording runs on from the range before ({gap * 1000:+.0f} ms "
            "apart), only the framing changes"
        )
        joined[index - 1] = before.model_copy(update={"end": seam})
        joined[index] = after.model_copy(
            update={
                "start": seam,
                "transition_in": CONTINUOUS if same_look else PUNCH,
                "reason": after.reason + note,
            }
        )
    return joined


def _same_take(before: EDLRange, after: EDLRange) -> bool:
    """Two plain ranges of one recording, one track, at normal speed."""
    plain = all(
        r.audio_source is None
        and r.video_source is None
        and r.speed == 1.0
        and not r.muted
        and r.freeze_at is None
        for r in (before, after)
    )
    return plain and before.source == after.source and before.audio_track == after.audio_track


def _subtract(
    start: float, end: float, cuts: list[tuple[float, float, str]]
) -> list[tuple[float, float, list[str]]]:
    """Split ``[start, end)`` around every cut inside it.

    Each piece after the first records the cut that ended the piece before it,
    so the EDL says why a continuous keep became two ranges.
    """
    pieces: list[tuple[float, float, list[str]]] = []
    cursor = start
    pending: list[str] = []
    for cut_start, cut_end, cut_id in cuts:
        if cut_end <= cursor or cut_start >= end:
            continue
        if cut_start > cursor:
            pieces.append((cursor, cut_start, pending))
            pending = []
        pending = [*pending, cut_id]
        cursor = max(cursor, cut_end)
    if cursor < end:
        pieces.append((cursor, end, pending))
    return pieces


def _look(item: PlanItem) -> dict:
    """The framing and pace an item asks of every range it becomes."""
    return {"zoom": item.zoom, "speed": item.speed, "grade": item.grade}


def _edge_note(start: float, end: float, low: float, high: float) -> str:
    moved = []
    if abs(low - start) >= 0.03:
        moved.append(f"in {low - start:+.2f}s")
    if abs(high - end) >= 0.03:
        moved.append(f"out {high - end:+.2f}s")
    return f"; {' and '.join(moved)} to the speech" if moved else ""


def _check_tail(
    edges: AcousticEdges | None, transcripts: dict[str, Transcript], ranges: list[EDLRange]
) -> None:
    """Say so when the voice carries on past the end of the edit."""
    if edges is None or not ranges:
        return
    last = ranges[-1]
    transcript = transcripts.get(last.effective_audio_source)
    if transcript is None:
        return
    heard = edges.check_tail(transcript, last.effective_audio_end)
    if heard > 0:
        edges.warnings.append(
            f"speech carries on for {heard:.2f}s after the edit ends at "
            f"{last.effective_audio_end:.2f}s in {last.effective_audio_source}; "
            "the last word may be cut"
        )


def _describe(start_reason: str, end_reason: str) -> str:
    parts = [p for p in (start_reason, end_reason) if p and "left as requested" not in p]
    return "; ".join(parts) if parts else "kept"


#: The longest frozen last frame `compile` adds on its own, in output seconds;
#: the same as a range's default `max_static_hold`.
FREEZE_LIMIT_S = 0.75


def fit_to_picture(edl: EDL, picture: dict[str, float]) -> tuple[EDL, list[str]]:
    """Keep every range inside its recording's picture; say what changed.

    A phone often stops the picture a little before the sound, and an out-point
    moved to the end of the speech can land past the last frame: the rendered
    range comes out short and every later shot moves. ``picture`` holds each
    source's video length. Up to `FREEZE_LIMIT_S` past it, the last frame is
    held under the rest of the words; further than that, the range ends with
    the picture.
    """
    ranges: list[EDLRange] = []
    notes: list[str] = []
    for rng in edl.ranges:
        length = picture.get(rng.effective_video_source)
        # A voice from another recording is checked against its picture already.
        if (
            length is None
            or rng.effective_audio_source != rng.effective_video_source
            or rng.visual_fill_strategy is not None
            or rng.effective_video_end <= length + 1e-3
            or length <= rng.effective_video_start
        ):
            ranges.append(rng)
            continue
        where = f"range {rng.start:.2f}-{rng.end:.2f}s of {rng.effective_video_source!r}"
        over = rng.effective_video_end - length
        held = rng.model_copy(update={"video_end": length})
        gap = held.unfilled_visual_duration
        if gap <= FREEZE_LIMIT_S:
            ranges.append(
                EDLRange.model_validate(
                    held.model_copy(
                        update={
                            "freeze_at": length,
                            "freeze_duration": round(gap, 3),
                            "visual_fill_strategy": VisualFillStrategy.FREEZE,
                            "visual_fill_reason": "The picture ends before the words do.",
                        }
                    ).model_dump()
                )
            )
            notes.append(
                f"{where} runs {over:.2f}s past the end of its picture ({length:.2f}s); "
                f"the last frame is held {gap:.2f}s under the last words"
            )
            continue
        cut = {"end": length, "video_end": None, "audio_end": None}
        ranges.append(EDLRange.model_validate(rng.model_copy(update=cut).model_dump()))
        notes.append(
            f"{where} runs {over:.2f}s past the end of its picture ({length:.2f}s); "
            "it now ends with the picture, and the words after it are cut"
        )
    if not notes:
        return edl, []
    return EDL.model_validate(edl.model_copy(update={"ranges": ranges}).model_dump()), notes
