"""Private SQLite files: create the database and WAL sidecars owner-only before SQLite does.

SQLite creates ``-wal`` and ``-shm`` files lazily under the process umask, so calling
``chmod`` after opening the connection leaves a race and permissive sidecars. Pre-creating
every file with mode 0600 closes both windows; the files are never truncated, so an
existing database or active WAL is left intact.
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path


def prepare(path: str | os.PathLike) -> Path:
    target = Path(path)
    if str(target) == ":memory:":
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    for candidate in (target, target.with_name(target.name + "-wal"),
                      target.with_name(target.name + "-shm")):
        try:
            fd = os.open(candidate, os.O_RDWR | os.O_CREAT, 0o600)
        except OSError:
            continue
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
        finally:
            os.close(fd)
    return target


def connect(path: str | os.PathLike, **kwargs):
    """Pre-create *path* and its WAL sidecars 0600, then return a sqlite3 connection."""
    prepare(path)
    return sqlite3.connect(str(path), **kwargs)
