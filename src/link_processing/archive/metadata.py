"""Authenticated private envelopes for the small human metadata projection.

The exact rendered digest binds hidden provenance to its public representation.
These rows are data, never approvals, and publication still requires the normal
review, authenticated bundle and generation compare-and-swap.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import hashlib

from link_processing.contracts import PipelineError, canonical_json, strict_json


_current: ContextVar[MetadataStore | None] = ContextVar("archive_metadata", default=None)


class MetadataStore:
    def __init__(self, state, authority):
        self.state, self.authority = state, authority
        state.connection.execute("CREATE TABLE IF NOT EXISTS metadata_envelopes "
            "(rendered_sha256 TEXT PRIMARY KEY, payload BLOB NOT NULL, signature TEXT NOT NULL)")

    def put(self, data: bytes, metadata: dict) -> None:
        digest = hashlib.sha256(data).hexdigest()
        payload = canonical_json({"schema_version": 1, "rendered_sha256": digest, "metadata": metadata})
        signature = self.authority.sign("private-metadata-v1", payload)
        with self.state.transaction() as connection:
            previous = connection.execute("SELECT payload,signature FROM metadata_envelopes WHERE rendered_sha256=?", (digest,)).fetchone()
            if previous is not None:
                if bytes(previous[0]) != payload or previous[1] != signature:
                    raise PipelineError("private-metadata-collision")
            else:
                connection.execute("INSERT INTO metadata_envelopes VALUES(?,?,?)", (digest, payload, signature))

    def get(self, data: bytes) -> dict | None:
        digest = hashlib.sha256(data).hexdigest()
        row = self.state.connection.execute("SELECT payload,signature FROM metadata_envelopes WHERE rendered_sha256=?", (digest,)).fetchone()
        if row is None:
            return None
        payload = bytes(row[0])
        if not self.authority.authenticated("private-metadata-v1", payload, row[1]):
            raise PipelineError("inauthentic-private-metadata")
        envelope = strict_json(payload, max_bytes=16 * 1024 * 1024)
        if (not isinstance(envelope, dict) or set(envelope) != {"schema_version", "rendered_sha256", "metadata"}
                or envelope["schema_version"] != 1 or envelope["rendered_sha256"] != digest
                or not isinstance(envelope["metadata"], dict)):
            raise PipelineError("invalid-private-metadata")
        return envelope["metadata"]


def current_metadata() -> MetadataStore | None:
    return _current.get()


@contextmanager
def use_metadata(store: MetadataStore):
    token = _current.set(store)
    try:
        yield store
    finally:
        _current.reset(token)


def metadata_context(method):
    """Bind each supervisor operation, including nested writer calls."""
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        store = self.metadata_store if hasattr(self, "metadata_store") else self.writer.metadata_store
        with use_metadata(store):
            return method(self, *args, **kwargs)
    return wrapped
