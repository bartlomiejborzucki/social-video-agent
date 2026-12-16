"""Atomic file publication and timestamps shared by every writer.

A finished file only ever appears under its final name complete: it is written
to a private sibling first, flushed to disk, and moved into place with an
atomic rename. The sibling's name is unique per write, so two concurrent runs
publishing the same target cannot trample each other's half-written file.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


@contextmanager
def atomic_target(target: Path) -> Iterator[Path]:
    """Yield a staging path; publish it as ``target`` only if the block succeeds.

    The staging path ends in ``.partial``, so a writer that infers the format
    from the file name (Pillow does) must be told the format explicitly.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(f".{target.name}.{uuid4().hex}.partial")
    try:
        yield partial
        # Windows refuses to flush a read-only handle (EBADF), so open for update.
        with partial.open("r+b") as handle:
            os.fsync(handle.fileno())
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)


def atomic_copy(source: Path, target: Path, *, verify: bool = False) -> Path:
    """Copy ``source`` to ``target``, which never exists half-written.

    ``verify``: read the published file back and compare it with what was
    read from ``source``; a mismatch is copied once more, then refused. A
    destination on another file system (a Windows drive under WSL, a network
    or cloud-synced folder) is where a copy can come back different, and a
    delivery should stop there rather than record a hash it will not match.
    """
    if not verify:
        with atomic_target(target) as partial:
            shutil.copy2(source, partial)
        return target
    for attempt in (1, 2):
        written = _copy_hashing(source, target)
        if sha256_file(target) == written:
            return target
        if attempt == 2:
            from social_video.errors import SocialVideoError

            raise SocialVideoError(
                f"{target} reads back different from {source.name} after copying it twice: "
                "the destination does not keep what is written (a file open in another "
                "program, a sync or antivirus tool rewriting it, a failing drive). Close it, "
                "or deliver to another folder."
            )
    return target


def _copy_hashing(source: Path, target: Path) -> str:
    """Copy through plain reads and writes; the SHA-256 of what was read."""
    import hashlib

    digest = hashlib.sha256()
    with atomic_target(target) as partial:
        with source.open("rb") as reader, partial.open("wb") as writer:
            for chunk in iter(lambda: reader.read(1024 * 1024), b""):
                digest.update(chunk)
                writer.write(chunk)
        shutil.copystat(source, partial)
    return digest.hexdigest()


def atomic_write_bytes(target: Path, data: bytes) -> Path:
    with atomic_target(target) as partial:
        partial.write_bytes(data)
    return target


def atomic_write_text(target: Path, text: str, *, newline: str | None = None) -> Path:
    """Write ``text`` as UTF-8; ``target`` is never seen truncated or half-written.

    ``newline`` is :func:`open`'s: ``""`` keeps the line endings the text has.
    """
    with (
        atomic_target(target) as partial,
        partial.open("w", encoding="utf-8", newline=newline) as handle,
    ):
        handle.write(text)
    return target


def sha256_file(path: Path) -> str:
    """The SHA-256 of a file's content, read in chunks so its size does not matter."""
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def utc_timestamp() -> str:
    """Now, in UTC, as the ISO-8601 seconds-precision string every artifact uses."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
