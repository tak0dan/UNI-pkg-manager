"""The engine's own JSON files: versioned, written atomically, never overwritten when unreadable."""

from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
from pathlib import Path

LIMIT = 2 * 1024 * 1024


class FileError(Exception):
    pass


def load(path: Path, kind: str) -> dict | None:
    """The file's contents, None when there is no file. Anything else that is wrong is an error."""
    try:
        with open(path, "rb") as fh:
            raw = fh.read(LIMIT + 1)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise FileError(f"cannot read {path}: {exc}") from exc
    if len(raw) > LIMIT:
        raise FileError(f"{path} is larger than {LIMIT} bytes; not reading it")
    try:
        data = json.loads(raw)
        if data["format"] != f"uni.{kind}" or not isinstance(data["version"], int):
            raise ValueError("not a uni file of this kind")
    except (ValueError, KeyError, TypeError) as exc:
        raise FileError(f"{path} is damaged ({exc}); move it away or repair it") from exc
    if data["version"] > 1:
        raise FileError(f"{path} was written by a newer uni; update uni to use it")
    return data


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)


def save(path: Path, kind: str, data: dict) -> None:
    text = json.dumps({"format": f"uni.{kind}", "version": 1, **data}, indent=1)
    if len(text.encode()) > LIMIT:
        raise FileError(f"{path} would grow past {LIMIT} bytes; not writing it")
    write_text(path, text)


@contextlib.contextmanager
def lock(path: Path, wait: bool = True):
    """An exclusive lock beside `path`, released when the process dies. Yields False when it is
    taken and `wait` is off."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + ".lock"), "a+b") as fh:
        try:
            if sys.platform == "win32":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except OSError:
            if wait:
                raise
            yield False
            return
        try:
            yield True
        finally:
            if sys.platform == "win32":
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
