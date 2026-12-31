"""Identity-preserving normalization, applied only after the URL security gate."""
from __future__ import annotations

from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
from link_processing.contracts import PipelineError

TRACKING_PARAMETERS = frozenset({"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "fbclid", "gclid"})


def canonical_safe_url(safe_url: str) -> str:
    try:
        parsed = urlsplit(safe_url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or "\\" in safe_url or any(ord(c) < 32 for c in safe_url):
            raise ValueError
        host = parsed.hostname.lower()
        if ":" in host:
            host = "[" + host + "]"
        port = parsed.port
        authority = host if port is None or (parsed.scheme, port) in {("http", 80), ("https", 443)} else f"{host}:{port}"
        query = [(key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True) if key.lower() not in TRACKING_PARAMETERS]
        return urlunsplit((parsed.scheme, authority, parsed.path or "/", urlencode(query), ""))
    except ValueError:
        raise PipelineError("invalid-safe-url") from None
