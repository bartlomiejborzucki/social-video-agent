"""Sound under the motion: whooshes on transitions, pops on graphics.

The files come from a local folder, or from the built-in set (a few CC0
effects listed by `@remotion/sfx`, downloaded once into the cache), and are
chosen by name: `whoosh`/`swoosh`/
`transition` for a transition, `pop`/`click`/`ding`/`tick` for a graphic
entering, `hit`/`boom`/`impact` for the hook card. Each lands exactly when its visual starts, a few
decibels under the voice, as an ordinary sound effect in the EDL. A scene of a
Claude Motion film counts as a graphic entering, though the import took its
element out of the plan.

Effects differ in level by more than any gain choice: a mouse click is a short
tick with a silent tail, a whoosh is loud throughout. Each file's loudest 50 ms
is measured, and one quieter than `REFERENCE_DB` is raised to it, so a click is
heard where a whoosh is; none is turned down.
"""

from __future__ import annotations

from pathlib import Path

from social_video.errors import SocialVideoError, ValidationError
from social_video.schemas.edl import EDL, OverlayKind, SoundEffect
from social_video.schemas.motion import MotionElementType, MotionPlan

AUDIO = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg"}
ROLES = {
    "transition": ("whoosh", "swoosh", "swish", "transition"),
    "graphic": ("pop", "click", "ding", "tick", "blip"),
    "hook": ("hit", "boom", "impact", "riser"),
}


#: Neutral CC0 effects from `@remotion/sfx` 4.0.538, renamed so ROLES finds
#: them. Meme sounds in that package quote other works and are left out, as is
#: `ding`, which is not released under a free licence.
BUILTIN = {
    "whoosh.wav": (
        "https://remotion.media/whoosh.wav",
        "d98f010fa5f03fd3f4f77418f8ba6a962d36e63357265772771c4ac69c1a63a7",
    ),
    "swoosh-whip.wav": (
        "https://remotion.media/whip.wav",
        "8713e68578c7f579bdfc24ff77fd3e3eefc1a9b5d1232a63c10800b81d0ead5f",
    ),
    "click-mouse.wav": (
        "https://remotion.media/mouse-click.wav",
        "887a9259203cafa24ad90274029d574ba29438bcdc87e6f384e4472f85736348",
    ),
}


def builtin_library(directory: Path | None = None) -> Path:
    """The built-in effects, downloaded once and checked against their hashes."""
    import hashlib
    import urllib.request

    from social_video.fsutil import atomic_write_bytes
    from social_video.paths import app_home

    target = directory or app_home() / "sfx" / "remotion-sfx-4.0.538"
    target.mkdir(parents=True, exist_ok=True)
    for name, (url, sha256) in BUILTIN.items():
        path = target / name
        if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == sha256:
            continue
        try:
            # The host refuses urllib's default User-Agent.
            request = urllib.request.Request(url, headers={"User-Agent": "social-video-agent"})
            with urllib.request.urlopen(request, timeout=60) as response:
                data = response.read()
        except OSError as exc:
            raise SocialVideoError(f"could not download the built-in effect {url}: {exc}") from exc
        if hashlib.sha256(data).hexdigest() != sha256:
            raise SocialVideoError(f"the built-in effect {url} does not match its pinned hash")
        atomic_write_bytes(path, data)
    return target


#: The level, in dBFS over the loudest 50 ms, a quieter effect is raised to:
#: about where the built-in whoosh sits.
REFERENCE_DB = -14.0


def effect_level(path: Path) -> float | None:
    """The loudest 50 ms of an effect, in dBFS; None when it cannot be decoded."""

    import numpy as np

    from social_video.ffmpeg.run import run_ffmpeg_bytes

    # At the mix's own rate: a click's energy is in the highs a speech rate drops.
    rate = 48000
    try:
        argv = ["-v", "error", "-i", str(path),
                "-map", "0:a:0", "-ac", "1", "-ar", str(rate), "-f", "f32le", "-"]  # fmt: skip
        raw = run_ffmpeg_bytes(argv, desc=f"measure {path.name}", timeout=120)
    except (OSError, SocialVideoError):
        return None
    samples = np.frombuffer(raw, dtype=np.float32).astype(np.float64)
    window = int(rate * 0.05)
    if len(samples) < window:
        return None
    power = np.convolve(np.square(samples), np.ones(window) / window, mode="valid")
    return float(10.0 * np.log10(power.max() + 1e-12))


def library(directory: Path) -> dict[str, list[Path]]:
    files = sorted(p for p in directory.rglob("*") if p.suffix.casefold() in AUDIO)
    return {
        role: [p for p in files if any(word in p.stem.casefold() for word in words)]
        for role, words in ROLES.items()
    }


def sync_sfx(
    edl: EDL, plan: MotionPlan, directory: Path, *, gain_db: float = -10.0
) -> tuple[EDL, list[SoundEffect]]:
    """Place one effect per transition and graphic, from the user's library."""
    if not directory.is_dir():
        raise ValidationError(f"no sound library at {directory}")
    found = library(directory)
    if not any(found.values()):
        names = ", ".join(sorted({w for words in ROLES.values() for w in words}))
        raise ValidationError(f"no usable effects in {directory}; name files with one of: {names}")
    placed = {round(effect.at, 2) for effect in edl.sound_effects}
    added: list[SoundEffect] = []
    turn = {role: 0 for role in ROLES}

    def pick(role: str) -> Path | None:
        options = found[role] or found["graphic"] or found["transition"]
        if not options:
            return None
        choice = options[turn[role] % len(options)]
        turn[role] += 1
        return choice

    moments: list[tuple[float, str, str]] = [
        (t.at - t.duration / 2, "transition", f"{t.style.value} transition at {t.at:.2f}s")
        for t in plan.transitions
    ]
    for element in plan.elements:
        role = "hook" if element.type is MotionElementType.HOOK_CARD else "graphic"
        if element.type is MotionElementType.PROGRESS:
            continue
        moments.append(
            (element.start, role, f"{element.type.value} entering at {element.start:.2f}s")
        )
        if element.type is MotionElementType.STRIKE:
            crossed, _replaced = element.strike_moments
            moments.append((crossed, "graphic", f"strike crossing out at {crossed:.2f}s"))
    for overlay in edl.overlays:
        if overlay.kind is OverlayKind.MOTION_FILM:
            at = overlay.start_in_output
            moments.append((at, "graphic", f"Motion film scene entering at {at:.2f}s"))
    levels: dict[Path, float | None] = {}
    for at, role, why in sorted(moments):
        at = max(0.0, round(at, 3))
        if round(at, 2) in placed:
            continue
        path = pick(role)
        if path is None:
            continue
        if path not in levels:
            levels[path] = effect_level(path)
        level = levels[path]
        raise_db = round(max(0.0, REFERENCE_DB - level), 1) if level is not None else 0.0
        raised = min(6.0, gain_db + raise_db)
        note = f" Raised {raised - gain_db:.1f} dB: the file is quiet." if raised > gain_db else ""
        effect = SoundEffect(
            path=str(path.resolve()), at=at, gain_db=raised,
            reason=f"Synced to the {why}.{note}",
        )  # fmt: skip
        added.append(effect)
        placed.add(round(at, 2))
    updated = edl.model_copy(update={"sound_effects": [*edl.sound_effects, *added]})
    return EDL.model_validate(updated.model_dump()), added


#: How `sync_sfx` begins the reason of each effect it places.
SYNCED = "Synced to the "


def resync_sfx(old: EDL, new: EDL, plan: MotionPlan | None) -> tuple[EDL, int, list[str]]:
    """Put the effects `motion sfx` placed on a replaced edit back on the new one.

    A recompile changes the output timeline, so the old moments are wrong;
    the effects are placed again from the motion plan, from the folder and at
    the level they came from. Effects placed by hand cannot be re-timed and
    are named instead. Returns the edit, how many were placed, and notes.
    """
    synced = [e for e in old.sound_effects if e.reason.startswith(SYNCED)]
    notes: list[str] = []
    by_hand = len(old.sound_effects) - len(synced)
    if by_hand:
        notes.append(
            f"{by_hand} sound effect(s) placed by hand in the replaced edl.json were timed on "
            "its timeline and are not carried; place them again"
        )
    if not synced or new.sound_effects:
        return new, 0, notes
    folders = {Path(e.path).parent for e in synced}
    folder = next(iter(folders))
    if plan is None or len(folders) != 1 or not folder.is_dir():
        notes.append(
            f"the replaced edl.json had {len(synced)} effect(s) from `motion sfx`, which could "
            "not be placed again (no motion plan, or their folder is gone); run `motion sfx` "
            "again"
        )
        return new, 0, notes
    # The level asked for: an effect's gain less the lift its quiet file got.
    first = Path(synced[0].path)
    level = effect_level(first) if first.is_file() else None
    lift = max(0.0, REFERENCE_DB - level) if level is not None else 0.0
    gain = synced[0].gain_db - lift if synced[0].gain_db < 6.0 else -10.0
    updated, added = sync_sfx(new, plan, folder, gain_db=round(max(-60.0, gain), 1))
    return updated, len(added), notes
