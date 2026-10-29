"""Persistent per-file timings used to weight Clever's progress reports."""
from __future__ import annotations

import json
import threading
from pathlib import Path


class TimingHistory:
    """Small, thread-safe EMA database scoped to one Clever build directory."""

    DEFAULTS = {"check": 0.01, "transpile": 0.5, "build": 1.0, "link": 2.0}

    def __init__(self, root: Path):
        self.path = root / "timings.json"
        self._lock = threading.Lock()
        self.data = {"schema": 1, "entries": {}}
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            if loaded.get("schema") == 1 and isinstance(loaded.get("entries"), dict):
                self.data = loaded
        except (OSError, json.JSONDecodeError, AttributeError):
            pass

    @staticmethod
    def _key(phase: str, subject: str) -> str:
        return phase + ":" + subject.replace("\\", "/")

    def estimate(self, phase: str, subject: str) -> float:
        with self._lock:
            item = self.data["entries"].get(self._key(phase, subject))
            if item:
                return max(0.001, float(item["seconds"]))
            values = [float(v["seconds"]) for k, v in self.data["entries"].items()
                      if k.startswith(phase + ":")]
        return max(0.001, sum(values) / len(values)) if values else self.DEFAULTS.get(phase, 1.0)

    def record(self, phase: str, subject: str, seconds: float) -> None:
        seconds = max(0.000001, float(seconds))
        key = self._key(phase, subject)
        with self._lock:
            old = self.data["entries"].get(key)
            count = int(old.get("samples", 0)) + 1 if old else 1
            average = seconds if old is None else float(old["seconds"]) * 0.7 + seconds * 0.3
            self.data["entries"][key] = {
                "seconds": average, "samples": count, "last_seconds": seconds,
            }

    def save(self) -> None:
        with self._lock:
            payload = json.dumps(self.data, indent=2) + "\n"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".json.tmp")
        temp.write_text(payload, encoding="utf-8")
        temp.replace(self.path)
