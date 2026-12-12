"""Short-lived, process-local coordination of identical public news searches."""

import asyncio
import hashlib
from collections import OrderedDict
from contextlib import asynccontextmanager
from dataclasses import dataclass
from time import monotonic
from weakref import WeakValueDictionary

from app.contexts.news.domain.models import NewsQuery


@dataclass(frozen=True)
class DiscoveryReceipt:
    completed: float
    ids: frozenset[str]
    status: str
    warnings: tuple[str, ...]


# Never cache generated answers, raw questions, snippets or article bodies. Followers
# must reload the shared database and pass the same temporal and evidence checks.
_recent: OrderedDict[tuple, DiscoveryReceipt] = OrderedDict()
_locks: WeakValueDictionary[tuple, asyncio.Lock] = WeakValueDictionary()


@asynccontextmanager
async def discovery_slot(query: NewsQuery, *, scope, refresh: bool):
    data = query.model_dump_json(exclude={"as_of", "window_start", "window_end"})
    window = (int(query.window_start.timestamp() // 60), int(query.window_end.timestamp() // 60))
    key = (scope, window, hashlib.sha256(data.encode()).digest())
    loop_key = (asyncio.get_running_loop(), key)
    started = monotonic()
    lock = _locks.setdefault(loop_key, asyncio.Lock())
    async with lock:
        cached = _recent.get(key)
        if cached and (
            monotonic() - cached.completed >= 60
            or (cached.completed < started and (refresh or cached.status != "complete"))
        ):
            cached = None

        def published(document_ids, outcome):
            # An incomplete pass is shared only with simultaneous callers.
            _recent[key] = DiscoveryReceipt(
                monotonic(), frozenset(document_ids), outcome["status"], tuple(outcome["warnings"])
            )
            _recent.move_to_end(key)
            if len(_recent) > 128:
                _recent.popitem(last=False)

        yield cached, published
