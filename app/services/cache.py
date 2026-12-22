"""Small thread-safe TTL cache with bounded size."""

import threading
import time

MAX_ITEMS = 500

_cache = {}
_lock = threading.Lock()


def _evict(now):
    expired = [key for key, (_value, expires_at) in _cache.items() if expires_at < now]
    for key in expired:
        _cache.pop(key, None)


def get(key):
    with _lock:
        item = _cache.get(key)
        if not item:
            return None
        value, expires_at = item
        if expires_at < time.time():
            _cache.pop(key, None)
            return None
        return value


def set(key, value, ttl_seconds=600):
    with _lock:
        _cache[key] = (value, time.time() + ttl_seconds)
        if len(_cache) > MAX_ITEMS:
            _evict(time.time())
            while len(_cache) > MAX_ITEMS:
                _cache.pop(next(iter(_cache)))


def clear():
    with _lock:
        _cache.clear()
