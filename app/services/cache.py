import threading
import time

_cache = {}
_lock = threading.Lock()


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


def clear():
    with _lock:
        _cache.clear()
