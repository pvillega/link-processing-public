"""Authentication caches confined to one uninterrupted verification pass.

No file bytes are cached. A new read or commit rechecks revocations and hashes.
This context never spans a writer event, browser action, model call or mutation.
"""
from contextvars import ContextVar
from functools import wraps

_current = ContextVar("archive_verification", default=None)


def verification_cache(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        current = _current.get()
        if current is not None and current[0] is self:
            return method(self, *args, **kwargs)
        token = _current.set((self, {}))
        try:
            return method(self, *args, **kwargs)
        finally:
            _current.reset(token)
    return wrapped


def current_cache(writer):
    current = _current.get()
    return current[1] if current is not None and current[0] is writer else None
