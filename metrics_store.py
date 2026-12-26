"""Thread-safe, synchronized hardware metric snapshots shared by all UIs."""
from __future__ import annotations

from copy import deepcopy
import threading
import time
from typing import Any, Mapping


_DEFAULT_DATA: dict[str, Any] = {
    "cpu": None,
    "ram": None,
    "gpus": {},
    "network": {},
    "drives": {},
}


class MetricsStore:
    """Publish complete polling cycles atomically for tray and overlay readers."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._data: dict[str, Any] = deepcopy(_DEFAULT_DATA)
        self._generation = 0
        self._sampled_at: float | None = None

    def update(self, category: str, key: str | None, value: dict[str, Any]) -> None:
        """Update one value (use publish_snapshot for synchronized poll cycles)."""
        with self._lock:
            if key is None:
                self._data[category] = dict(value)
            else:
                section = self._data.setdefault(category, {})
                section[key] = dict(value)
            self._generation += 1

    def publish_snapshot(
        self,
        data: Mapping[str, Any],
        sampled_at: float | None = None,
    ) -> int:
        """Atomically replace every metric group with one polling-cycle result."""
        snapshot = {
            "cpu": deepcopy(data.get("cpu")),
            "ram": deepcopy(data.get("ram")),
            "gpus": deepcopy(data.get("gpus") or {}),
            "network": deepcopy(data.get("network") or {}),
            "drives": deepcopy(data.get("drives") or {}),
        }
        with self._lock:
            self._data = snapshot
            self._generation += 1
            self._sampled_at = time.monotonic() if sampled_at is None else float(sampled_at)
            return self._generation

    def snapshot(self) -> dict[str, Any]:
        """Return an independent copy of the latest complete metric data."""
        with self._lock:
            return deepcopy(self._data)

    def versioned_snapshot(self) -> tuple[dict[str, Any], int, float | None]:
        """Return data and its generation from the same atomic read."""
        with self._lock:
            return deepcopy(self._data), self._generation, self._sampled_at

    def clear(self) -> None:
        """Reset readings at the start of a new monitoring session."""
        with self._lock:
            self._data = deepcopy(_DEFAULT_DATA)
            self._generation += 1
            self._sampled_at = None


metrics_store = MetricsStore()
