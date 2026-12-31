"""Public HTTP broker. All response bodies go to assigned private files.

libcurl keeps hostname-based TLS verification while RESOLVE pins each connection.
Every redirect and reconnect gets fresh public-DNS validation. No proxies,
credentials, cookies, implicit redirects, uploads, or decompression are enabled.
"""
from __future__ import annotations
from dataclasses import dataclass, field
import hashlib
import ipaddress
import os
from pathlib import Path
import re
import time
from urllib.parse import urljoin
from typing import Callable

from link_processing.collect.pacing import PacingGate
from link_processing.collect.url_policy import ParsedURL, URLPolicyError, parse_url, resolve_public, validate_address


class FetchError(RuntimeError):
    def __init__(self, code: str, *, pending_redirect: dict | None = None):
        self.code = code
        self.pending_redirect = pending_redirect
        super().__init__(code)

@dataclass(frozen=True)
class FetchLimits:
    response_bytes: int = 16 * 1024 * 1024
    total_bytes: int = 64 * 1024 * 1024
    headers_bytes: int = 64 * 1024
    redirects: int = 5
    requests: int = 12
    duration_seconds: float = 120
    connect_seconds: float = 10
    request_seconds: float = 30

@dataclass(frozen=True)
class ReadGrant:
    url: str
    purpose: str = "document"
    allowed_hosts: tuple[str, ...] = ()
    path_prefixes: tuple[str, ...] = ()
    allow_transient_signature: bool = False
    platform: str = ""
    account: str = "public"
    expected_content_types: tuple[str, ...] = ()
    approved_redirects: tuple[tuple[str, str], ...] = ()
    redirect_allowed_hosts: tuple[str, ...] = ()
    denied_urls: tuple[str, ...] = ()
    # Selected by the supervisor for secondary pages, never by source content.
    optional_youtube_embeds: bool = False

    def validate_target(self, target: str, *, redirect: bool) -> ParsedURL:
        signed_read=self.allow_transient_signature and self.purpose in {"attachment","transcript"}
        parsed = parse_url(target, allow_secret_query=signed_read, derived=redirect or self.purpose != "document")
        if parsed.url in self.denied_urls:
            raise FetchError("content-rejection-latched")
        start = parse_url(self.url, allow_secret_query=signed_read)
        if start.scheme == "https" and parsed.scheme != "https": raise FetchError("redirect-downgrade")
        allowed = self.allowed_hosts or (start.host,)
        host_redirect = redirect and parsed.scheme == "https" and parsed.host in self.redirect_allowed_hosts
        if parsed.host not in allowed and not host_redirect and not (redirect and any(destination == parsed.url for _, destination in self.approved_redirects)):
            raise FetchError("redirect-grant-required")
        if self.path_prefixes and not any(parsed.path == prefix or parsed.path.startswith(prefix.rstrip("/") + "/") for prefix in self.path_prefixes): raise FetchError("path-grant-required")
        if self.purpose not in {"document", "same-document-page", "quote", "thread", "transcript", "attachment"}: raise FetchError("invalid-purpose")
        return parsed

    def permits_redirect_edge(self, source: ParsedURL, target: ParsedURL) -> bool:
        ordinary = self.allowed_hosts or (parse_url(self.url, allow_secret_query=self.allow_transient_signature).host,)
        return (target.host in ordinary
                or (target.scheme == "https" and target.host in self.redirect_allowed_hosts)
                or (source.url, target.url) in self.approved_redirects)


def pending_redirect(source: str, target: str, resolver: Callable[[ParsedURL], tuple[str, ...]], *, target_observed: bool = False) -> dict | None:
    """Validate a proposed redirect without requesting its destination."""
    try:
        origin = parse_url(source, derived=True)
        destination = parse_url(target, derived=True)
        if origin.has_secret_query or destination.has_secret_query:
            return None
        if origin.scheme == "https" and destination.scheme != "https":
            return None
        addresses = tuple(validate_address(address) for address in resolver(destination))
        if not addresses:
            return None
        return {"source_url": origin.url, "target_url": destination.url,
                "validation": "public-dns-validated", "target_observed": target_observed}
    except (URLPolicyError, OSError, ValueError):
        return None

@dataclass(frozen=True)
class FetchResult:
    path: Path
    sha256: str
    size: int
    content_type: str
    status: int
    source_url: str
    resolved_url: str
    visited_urls: tuple[str, ...]
    redirect_edges: tuple[tuple[str, str], ...]
    response_complete: bool = True
    private_resolved_url: str = field(default='',repr=False)

class PublicHTTPBroker:
    def __init__(self, pacing: PacingGate, limits: FetchLimits = FetchLimits(), *, resolver: Callable[[ParsedURL], tuple[str, ...]] = resolve_public):
        self.pacing, self.limits, self.resolver = pacing, limits, resolver
        self.requests = 0
        self.bytes = 0
        self.started = time.monotonic()
        if min(limits.response_bytes, limits.total_bytes, limits.headers_bytes, limits.requests) <= 0 or not 0 <= limits.redirects <= 20 or limits.duration_seconds <= 0: raise ValueError("invalid-fetch-policy")

    def _quota(self) -> None:
        if self.requests >= self.limits.requests: raise FetchError("request-budget")
        if self.bytes >= self.limits.total_bytes: raise FetchError("byte-budget")
        if time.monotonic() - self.started >= self.limits.duration_seconds: raise FetchError("time-budget")

    def fetch(self, grant: ReadGrant, destination: Path) -> FetchResult:
        try:
            import pycurl
        except ImportError: raise FetchError("transport-unavailable") from None
        if destination.exists() or destination.is_symlink(): raise FetchError("destination-exists")
        target = grant.url
        visits: list[str] = []
        redirects: list[tuple[str, str]] = []
        try:
            for redirect in range(self.limits.redirects + 1):
                self._quota()
                parsed = grant.validate_target(target, redirect=bool(redirect))
                addresses = tuple(validate_address(a) for a in self.resolver(parsed))
                if not addresses: raise FetchError("dns-unavailable")
                # Production resolver validates ALL answers. The pin is one address,
                # not a hostname that a transport could resolve again.
                address = str(ipaddress.ip_address(addresses[0]))
                pin = "[" + address + "]" if ":" in address else address
                fd = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
                headers: dict[str, list[str]] = {}
                header_bytes = body_bytes = 0
                header_status = 0
                abort: str | None = None
                digest = hashlib.sha256()
                handle = pycurl.Curl()
                try:
                    with os.fdopen(fd, "wb") as stream:
                        def body(data: bytes) -> int:
                            nonlocal body_bytes, abort
                            # Caption redirects/errors need only headers. Do
                            # not retain their arbitrary binary payloads.
                            if grant.expected_content_types and not 200<=header_status<300:
                                body_bytes+=len(data); self.bytes+=len(data)
                                if body_bytes>self.limits.response_bytes or self.bytes>self.limits.total_bytes:
                                    abort='byte-budget'; return 0
                                if time.monotonic()-self.started>self.limits.duration_seconds:
                                    abort='time-budget'; return 0
                                return len(data)
                            if grant.expected_content_types and 200<=header_status<300:
                                types=headers.get("content-type", [])
                                if len(types)!=1 or types[0].split(";",1)[0].strip().lower() not in grant.expected_content_types:
                                    abort="unverified-content-type"; return 0
                            body_bytes += len(data)
                            self.bytes += len(data)
                            if body_bytes > self.limits.response_bytes or self.bytes > self.limits.total_bytes:
                                abort = "byte-budget"; return 0
                            if time.monotonic() - self.started > self.limits.duration_seconds:
                                abort = "time-budget"; return 0
                            stream.write(data); digest.update(data)
                            return len(data)
                        def header(data: bytes) -> int:
                            nonlocal header_bytes, header_status, abort
                            header_bytes += len(data)
                            if header_bytes > self.limits.headers_bytes:
                                abort = "header-budget"; return 0
                            if data.startswith(b"HTTP/"):
                                try: header_status = int(data.split()[1])
                                except (ValueError, IndexError): abort = "invalid-response"; return 0
                                headers.clear()
                            elif b":" in data:
                                key, value = data.split(b":", 1)
                                name = key.decode("ascii", "strict").lower()
                                if not re.fullmatch(r"[a-z0-9!#$%&'*+.^_`|~-]+", name): abort = "invalid-response"; return 0
                                text = value.strip().decode("latin-1")
                                if any(ord(c) < 32 and c != "\t" for c in text): abort = "invalid-response"; return 0
                                headers.setdefault(name, []).append(text)
                            return len(data)
                        handle.setopt(pycurl.URL, parsed.url.encode("ascii"))
                        handle.setopt(pycurl.RESOLVE, [f"{parsed.host}:{parsed.port}:{pin}"])
                        handle.setopt(pycurl.PROXY, "")
                        handle.setopt(pycurl.NOPROXY, "*")
                        handle.setopt(pycurl.FOLLOWLOCATION, 0)
                        handle.setopt(pycurl.MAXREDIRS, 0)
                        handle.setopt(pycurl.PROTOCOLS, pycurl.PROTO_HTTP | pycurl.PROTO_HTTPS)
                        handle.setopt(pycurl.REDIR_PROTOCOLS, pycurl.PROTO_HTTP | pycurl.PROTO_HTTPS)
                        handle.setopt(pycurl.SSL_VERIFYPEER, 1)
                        handle.setopt(pycurl.SSL_VERIFYHOST, 2)
                        handle.setopt(pycurl.NETRC, pycurl.NETRC_IGNORED)
                        handle.setopt(pycurl.NOSIGNAL, 1)
                        handle.setopt(pycurl.FRESH_CONNECT, 1)
                        handle.setopt(pycurl.FORBID_REUSE, 1)
                        handle.setopt(pycurl.HTTPGET, 1)
                        handle.setopt(pycurl.HTTP_CONTENT_DECODING, 0)
                        handle.setopt(pycurl.HTTPHEADER, ["Accept-Encoding: identity", "Accept: text/html, application/pdf, text/plain, application/json;q=0.8"])
                        handle.setopt(pycurl.USERAGENT, "link-processing/0.1 (bounded archival client)")
                        handle.setopt(pycurl.WRITEFUNCTION, body)
                        handle.setopt(pycurl.HEADERFUNCTION, header)
                        with self.pacing.operation(grant.platform or parsed.host, grant.account) as feedback:
                            # Pacing/backoff can consume the remaining batch time.
                            # Recheck after acquiring it, before issuing a request.
                            self._quota()
                            remaining = self.limits.duration_seconds - (time.monotonic() - self.started)
                            handle.setopt(pycurl.CONNECTTIMEOUT_MS, max(1, int(min(remaining, self.limits.connect_seconds) * 1000)))
                            handle.setopt(pycurl.TIMEOUT_MS, max(1, int(min(remaining, self.limits.request_seconds) * 1000)))
                            self.requests += 1
                            try: handle.perform()
                            except (pycurl.error, UnicodeError): raise FetchError(abort or "transport-failed") from None
                            status = handle.getinfo(pycurl.RESPONSE_CODE)
                            peer = handle.getinfo(pycurl.PRIMARY_IP)
                            if str(ipaddress.ip_address(peer)) != address: raise FetchError("peer-mismatch")
                            feedback.status = status
                            feedback.retry_after = (headers.get("retry-after") or [None])[0]
                        stream.flush(); os.fsync(stream.fileno())
                        if header_status != status: raise FetchError("invalid-response")
                        if parsed.has_secret_query:
                            # No transient signed URL can become a provenance alias.
                            public_visit = ""
                        else: public_visit = parsed.url
                        if public_visit: visits.append(public_visit)
                        if status in {301, 302, 303, 307, 308}:
                            locations = headers.get("location", [])
                            if len(locations) != 1 or not locations[0]: raise FetchError("invalid-redirect")
                            next_target = urljoin(parsed.url, locations[0])
                            try:
                                next_parsed = grant.validate_target(next_target, redirect=True)
                                if not grant.permits_redirect_edge(parsed, next_parsed):
                                    raise FetchError("redirect-grant-required")
                            except FetchError as error:
                                if error.code == "redirect-grant-required":
                                    candidate = pending_redirect(public_visit, next_target, self.resolver) if public_visit else None
                                    raise FetchError(error.code, pending_redirect=candidate) from None
                                raise
                            if redirect == self.limits.redirects: raise FetchError("redirect-budget")
                            if next_parsed.url in visits: raise FetchError("redirect-cycle")
                            if public_visit and not next_parsed.has_secret_query: redirects.append((public_visit, next_parsed.url))
                            target = next_target
                            destination.unlink()
                            continue
                        if status == 429: raise FetchError("rate-limited")
                        if status in {401, 403}: raise FetchError("access-denied")
                        if status < 200 or status >= 300: raise FetchError("source-unavailable")
                        encodings = headers.get("content-encoding", [])
                        if encodings and encodings != ["identity"]: raise FetchError("unsupported-content-encoding")
                        lengths = headers.get("content-length", [])
                        if len(lengths) > 1 or (lengths and (not lengths[0].isdigit() or int(lengths[0]) != body_bytes)): raise FetchError("incomplete-response")
                        types = headers.get("content-type", [])
                        if len(types) != 1: raise FetchError("unverified-content-type")
                        content_type = types[0].split(";", 1)[0].strip().lower()
                        if not re.fullmatch(r"[a-z0-9.+-]+/[a-z0-9.+-]+", content_type): raise FetchError("unverified-content-type")
                        source = parse_url(grant.url, allow_secret_query=grant.allow_transient_signature)
                        return FetchResult(destination, digest.hexdigest(), body_bytes, content_type, status, "" if source.has_secret_query else source.url, "" if parsed.has_secret_query else parsed.url, tuple(visits), tuple(redirects),private_resolved_url=parsed.url if grant.allow_transient_signature else '')
                finally:
                    handle.close()
            raise FetchError("redirect-budget")
        except (FetchError, URLPolicyError, OSError, ValueError):
            try: destination.unlink()
            except FileNotFoundError: pass
            raise
