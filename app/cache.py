"""Small process-local TTL cache.

The cache is intentionally in-memory. A fresh process starts cold, which is the
right behaviour for a stateless container and for Vercel Fluid instances.
"""

from __future__ import annotations

import copy
import threading
import time
from typing import Any


class TTLCache:
    def __init__(self, ttl_seconds: float, max_items: int = 512):
        if ttl_seconds < 0:
            raise ValueError("ttl_seconds must be >= 0")
        self.ttl_seconds = ttl_seconds
        self.max_items = max_items
        self._lock = threading.Lock()
        self._items: dict[str, tuple[float, Any]] = {}

    def get(self, key: str) -> Any | None:
        now = time.monotonic()
        with self._lock:
            item = self._items.get(key)
            if item is None:
                return None
            expires_at, value = item
            if expires_at <= now:
                self._items.pop(key, None)
                return None
            return copy.deepcopy(value)

    def set(self, key: str, value: Any) -> None:
        if self.ttl_seconds == 0 or self.max_items <= 0:
            return
        expires_at = time.monotonic() + self.ttl_seconds
        with self._lock:
            self._items[key] = (expires_at, copy.deepcopy(value))
            self._evict()

    def clear(self) -> None:
        with self._lock:
            self._items.clear()

    def _evict(self) -> None:
        now = time.monotonic()
        expired = [key for key, (expires_at, _) in self._items.items() if expires_at <= now]
        for key in expired:
            self._items.pop(key, None)
        while len(self._items) > self.max_items:
            oldest = min(self._items, key=lambda key: self._items[key][0])
            self._items.pop(oldest, None)
