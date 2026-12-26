"""Access-scope-isolated TTL + LRU cache for retrieved Document TypedDicts."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import time
from collections import OrderedDict

from app.config import settings
from app.models.document import Account, Document


def make_access_scope(account: Account | None) -> str:
    """Compute an isolated cache namespace key for anonymous or authenticated access."""
    if account is None:
        return "anon"
    raw = (
        f"{account['login_url']}|{account['username']}|"
        f"{account['password']}|{account['cookie']}"
    ).encode()
    return f"acct:{hashlib.sha256(raw).hexdigest()[:24]}"


class AccountIsolatedCache:
    """In-memory TTL + LRU cache strictly partitioned by access scope."""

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

    async def get_document(self, scope: str, url: str) -> Document | None:
        """Return an independent deep copy of cached Document for (scope, url) if unexpired."""
        key = (scope, url)
        async with self._lock:
            entry = self._store.get(key)
            if entry is None:
                return None
            expires_at, doc = entry
            if time.monotonic() > expires_at:
                del self._store[key]
                return None
            self._store.move_to_end(key)
            return copy.deepcopy(doc)

    async def set_document(self, scope: str, url: str, document: Document) -> None:
        """Store an independent deep copy of Document under (scope, url) with TTL and LRU."""
        key = (scope, url)
        expires_at = time.monotonic() + self._ttl
        async with self._lock:
            self._store[key] = (expires_at, copy.deepcopy(document))
            self._store.move_to_end(key)
            while len(self._store) > self._max_items:
                self._store.popitem(last=False)

    async def invalidate(self, scope: str, url: str) -> None:
        """Remove a specific (scope, url) entry if cached."""
        async with self._lock:
            self._store.pop((scope, url), None)

    async def clear(self) -> None:
        """Clear all cached entries."""
        async with self._lock:
            self._store.clear()

    async def size(self) -> int:
        """Return current number of entries in cache."""
        async with self._lock:
            return len(self._store)


document_cache = AccountIsolatedCache()
