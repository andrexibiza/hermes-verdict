"""Circuit breaker: a provider that keeps failing is skipped for a cooldown period."""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)


class Breaker:
    def __init__(self, path: str | Path, *, failures: int = 3, cooldown_s: float = 60.0,
                 now=time.time):
        self.path = Path(path)
        self.threshold = max(1, int(failures))
        self.cooldown_s = float(cooldown_s)
        self._now = now
        self._lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, data: dict) -> None:
        try:
            tmp = self.path.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=True, sort_keys=True)
            os.replace(tmp, self.path)
        except OSError as exc:  # the breaker must never break a call
            logger.debug("verdict breaker: could not save: %s", exc)

    def is_open(self, name: str) -> bool:
        with self._lock:
            entry = self._load().get(name)
        if not isinstance(entry, dict):
            return False
        return float(entry.get("until") or 0.0) > float(self._now())

    def fail(self, name: str) -> None:
        with self._lock:
            data = self._load()
            raw = data.get(name)
            entry = raw if isinstance(raw, dict) else {}
            fails = int(entry.get("fails") or 0) + 1
            if fails >= self.threshold:
                data[name] = {"fails": 0, "until": float(self._now()) + self.cooldown_s}
            else:
                data[name] = {"fails": fails, "until": float(entry.get("until") or 0.0)}
            self._save(data)

    def success(self, name: str) -> None:
        with self._lock:
            data = self._load()
            if name in data:
                del data[name]
                self._save(data)

    def snapshot(self) -> dict:
        with self._lock:
            data = self._load()
        now = float(self._now())
        out = {}
        for name, entry in data.items():
            if not isinstance(entry, dict):
                continue
            until = float(entry.get("until") or 0.0)
            out[name] = {"fails": int(entry.get("fails") or 0),
                         "open": until > now,
                         "open_for_s": max(0, int(until - now))}
        return out
