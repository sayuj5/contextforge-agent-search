"""Account-isolated TTL + LRU cache for retrieved documents."""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict

from app.config import settings
from app.models import Document


class AccountIsolatedCache:
    """In-memory TTL + LRU cache strictly partitioned by account_id."""

    def __init__(
        self,
        *,
        ttl_seconds: float | None = None,
        max_items: int | None = None,
    ) -> None:
        self._ttl = ttl_seconds if ttl_seconds is not None else settings.cache_ttl_seconds
        self._max_items = max_items if max_items is not None else settings.cache_max_items
        self._store: OrderedDict[tuple[str, str], tuple[float, Document]] = OrderedDict()
        self._lock = asyncio.Lock()

    async def get_document(self, account_id: str, url: str) -> Document | None:
        """Return cached Document for (account_id, url) if present and unexpired."""
        key = (account_id, url)
        async with self._lock:
            entry = self._store.get(key)
            if entry is None:
                return None
            expires_at, doc = entry
            if time.monotonic() > expires_at:
                del self._store[key]
                return None
            self._store.move_to_end(key)
            return doc.model_copy(deep=True)

    async def set_document(self, account_id: str, url: str, document: Document) -> None:
        """Store a Document under (account_id, url) with TTL and LRU eviction."""
        if document.account_id != account_id:
            raise ValueError("Document account_id does not match cache key account_id")
        key = (account_id, url)
        expires_at = time.monotonic() + self._ttl
        async with self._lock:
            self._store[key] = (expires_at, document.model_copy(deep=True))
            self._store.move_to_end(key)
            while len(self._store) > self._max_items:
                self._store.popitem(last=False)

    async def invalidate(self, account_id: str, url: str) -> None:
        """Remove a specific (account_id, url) entry if cached."""
        async with self._lock:
            self._store.pop((account_id, url), None)

    async def clear(self) -> None:
        """Clear all cached entries."""
        async with self._lock:
            self._store.clear()

    async def size(self) -> int:
        """Return current number of entries in cache."""
        async with self._lock:
            return len(self._store)


document_cache = AccountIsolatedCache()
